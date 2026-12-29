# Security Policy

## Reporting a vulnerability

Please do not open a public issue for security problems. Report them
privately to the maintainer, Aaron Samuvel (aaronsamuvel@zohomail.in),
with a description of the issue, steps to reproduce, and the impact you
observed. You will get an acknowledgement as soon as possible, and a fix
or mitigation plan once the report is confirmed.

## Scope notes

Resilix can restart, scale, and throttle services through its remediation
playbook. Run it only against systems you own or are authorised to
operate, keep its credentials scoped to the minimum permissions, and
review the whitelist of allowed actions before enabling automation.
Never commit secrets or `.env` files; use environment variables.
