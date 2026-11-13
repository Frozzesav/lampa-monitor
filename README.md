# External service monitoring

Generic availability, certificate, backup and worker checks. Target addresses and credentials are supplied through GitHub Secrets. Detailed results are sent only to configured Telegram/email recipients. Public logs contain no target addresses or incident details.

Uses standard GitHub-hosted runners in a public repository. Scheduled Actions can be delayed; public repository schedules may be disabled after 60 days without repository activity.

Monthly maintenance runs regression tests on the first day of each month at
06:23 UTC (09:23 Moscow) and commits `maintenance.json` only after they pass.
The report contains the test timestamp and tested commit, with no target or
credentials. This supplies regular repository activity. The existing 45-day
warning remains a fallback if maintenance stops running. Only the maintenance
job has repository write permission; it uses the short-lived built-in token.
