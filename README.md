# External service monitoring

Generic availability, certificate, backup and worker checks. Target addresses and credentials are supplied through GitHub Secrets. Detailed results are sent only to configured Telegram/email recipients. Public logs contain no target addresses or incident details.

Uses standard GitHub-hosted runners in a public repository. Scheduled Actions can be delayed; public repository schedules may be disabled after 60 days without repository activity.
