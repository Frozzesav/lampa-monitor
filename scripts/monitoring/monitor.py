#!/usr/bin/env python3
"""External production checks and per-channel incident/recovery notifications."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
import hashlib
import json
import os
from pathlib import Path
import smtplib
import socket
import ssl
import subprocess
import time
import urllib.parse
import urllib.request

HOST = os.environ['MONITOR_HOST']
REPEAT_SECONDS = 6 * 3600


def public_health():
    for _ in range(2):
        try:
            with urllib.request.urlopen(f'https://{HOST}/api/health', timeout=20) as response:
                data = json.load(response)
            if data.get('status') == 'ok' and data.get('database') == 'ok':
                return []
        except Exception:
            pass
    return ['CRM или база недоступны через HTTPS.']


def certificate():
    try:
        with socket.create_connection((HOST, 443), timeout=15) as raw:
            with ssl.create_default_context().wrap_socket(raw, server_hostname=HOST) as connection:
                expiry = ssl.cert_time_to_seconds(connection.getpeercert()['notAfter'])
        days = int((expiry - time.time()) / 86400)
        return [f'TLS-сертификат истекает через {days} дн.'] if days < 14 else []
    except Exception:
        return ['Не удалось проверить действующий TLS-сертификат CRM.']


def snapshot_problems(data):
    problems = []
    if data.get('sql_backup_last_ok') is False:
        problems.append('Последний запуск SQL-бэкапа завершился ошибкой.')
    if data.get('offsite_backup_last_ok') is False:
        problems.append('Последний внешний бэкап завершился ошибкой.')
    if data.get('disk_used_percent') is None:
        problems.append('Не удалось проверить заполнение диска VPS.')
    elif data['disk_used_percent'] >= 80:
        problems.append(f"Диск VPS заполнен на {data['disk_used_percent']}%.")
    for key, hours, label in [('sql_backup_age_seconds', 30, 'SQL-бэкап'),
                              ('system_export_age_seconds', 3, 'Системный экспорт'),
                              ('offsite_backup_age_seconds', 36, 'Внешний зашифрованный бэкап'),
                              ('s3_offsite_backup_age_seconds', 36, 'Внешний бэкап S3')]:
        value = data.get(key)
        if value is None or value < 0 or value > hours * 3600:
            problems.append(f'{label}: нет подтверждённой копии моложе {hours} ч.')
    containers = data.get('containers')
    if not containers:
        problems.append('Нет доступа к проверке контейнеров Docker.')
    else:
        for service in ('db', 'web', 'scheduler', 'push-worker'):
            item = containers.get(service, {})
            if not item.get('running') or item.get('health') in ('unhealthy', 'starting'):
                problems.append(f'Контейнер {service} остановлен или не готов.')
            if service in ('scheduler', 'push-worker'):
                if not item.get('heartbeat'):
                    problems.append(f'Нет успешного цикла {service} за 15 минут.')
                if item.get('recent_errors', 0):
                    problems.append(f'{service}: ошибки за последние 15 минут.')
    queues = data.get('queues')
    if queues is None:
        problems.append('Не удалось проверить очереди уведомлений.')
    else:
        for name, item in queues.items():
            if item.get('stale', 0):
                problems.append(f"Очередь {name}: {item['stale']} задач ожидают больше 15 минут.")
            if item.get('failed', 0):
                problems.append(f"Очередь {name}: {item['failed']} ошибочных задач.")
    return problems


def private_health():
    try:
        result = subprocess.run(['ssh', '-i', os.environ['MONITOR_SSH_KEY_FILE'],
                                 '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
                                 '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=15',
                                 '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=2',
                                 '-o', 'UserKnownHostsFile=' + os.environ['MONITOR_KNOWN_HOSTS_FILE'],
                                 os.environ['MONITOR_SSH_TARGET']],
                                capture_output=True, text=True, timeout=180, check=True)
        data = json.loads(result.stdout)
        from datetime import datetime
        if abs(time.time() - datetime.fromisoformat(data['at']).timestamp()) > 300:
            return ['Снимок мониторинга VPS устарел или часы сервера неверны.']
        return snapshot_problems(data)
    except Exception:
        return ['VPS недоступен по SSH или внутренняя проверка завершилась ошибкой.']


def telegram(message):
    payload = urllib.parse.urlencode({'chat_id': os.environ['TELEGRAM_CHAT_ID'], 'text': message}).encode()
    url = 'https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/sendMessage'
    with urllib.request.urlopen(urllib.request.Request(url, data=payload), timeout=20) as response:
        if not json.load(response).get('ok'):
            raise RuntimeError('Telegram rejected notification')


def email(message):
    config = json.loads(os.environ['MONITOR_SMTP_JSON'])
    mail = EmailMessage()
    mail['From'] = config['fromEmail']
    mail['To'] = os.environ['MONITOR_EMAIL_TO']
    mail['Subject'] = message.splitlines()[0]
    mail.set_content(message)
    context = ssl.create_default_context()
    if config['secure']:
        connection = smtplib.SMTP_SSL(config['host'], int(config['port']), timeout=25, context=context)
    else:
        connection = smtplib.SMTP(config['host'], int(config['port']), timeout=25)
    with connection as smtp:
        if not config['secure']:
            smtp.ehlo()
            smtp.starttls(context=context)
            smtp.ehlo()
        smtp.login(config['username'], config['password'])
        smtp.send_message(mail)


def deliver(problems, state, now, senders=None, test=False):
    senders = senders or {'telegram': telegram, 'email': email}
    fingerprint = hashlib.sha256(json.dumps(sorted(problems), ensure_ascii=False).encode()).hexdigest()
    errors = []
    for channel, send in senders.items():
        previous = state.get(channel, {})
        changed = previous.get('fingerprint') != fingerprint
        recovery = not problems and previous.get('incident', False)
        repeat = problems and now - previous.get('sent_at', 0) >= REPEAT_SECONDS
        if not test and not (problems and (changed or repeat) or recovery):
            # Establish a quiet initial healthy baseline without claiming a delivery.
            if not previous and not problems:
                state[channel] = {'fingerprint': fingerprint, 'incident': False, 'sent_at': 0}
            continue
        title = ('[ТЕСТ] CRM: мониторинг подключён' if test else
                 'CRM: обнаружена проблема' if problems else 'CRM: работа восстановлена')
        body = title + '\n\n' + ('\n'.join('• ' + p for p in problems) if problems else
                                       'Проверки CRM, VPS, фоновых задач, бэкапов и TLS пройдены.')
        if test:
            body = title + '\n\nПроверка канала оповещений. Это тест, аварии не объявлялись.'
        body += '\n\nhttps://' + HOST
        try:
            send(body)
            if not test:
                state[channel] = {'fingerprint': fingerprint, 'incident': bool(problems), 'sent_at': now}
        except Exception as error:
            # Never print exception messages: HTTP errors can contain the bot token URL.
            errors.append(channel + ': ' + type(error).__name__)
    return errors


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--state', default='.monitor-state/state.json')
    parser.add_argument('--test-alert', action='store_true')
    args = parser.parse_args()
    path = Path(args.state)
    try:
        state = json.loads(path.read_text()) if path.exists() else {}
    except ValueError:
        state = {}
    if args.test_alert:
        problems = []
    else:
        with ThreadPoolExecutor(max_workers=3) as executor:
            problems = sum(executor.map(lambda f: f(), [public_health, certificate, private_health]), [])
    updated = os.environ.get('MONITOR_CODE_UPDATED_AT')
    if not args.test_alert and updated and time.time() - int(updated) > 45 * 86400:
        problems.append('Обновите репозиторий мониторинга: GitHub может отключить расписание после 60 дней без активности.')
    errors = deliver(problems, state, time.time(), test=args.test_alert)
    if not args.test_alert:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(state))
        temporary.replace(path)
    print(json.dumps({'check_completed': True, 'notification_errors': len(errors), 'test': args.test_alert}))
    # Incidents are reported through channels; failed deliveries also fail the workflow.
    return 1 if errors else 0


if __name__ == '__main__':
    raise SystemExit(main())
