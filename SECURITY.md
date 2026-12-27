# Security Policy

## Supported Versions

Security fixes go into the latest release of
[`bookery-cli`](https://pypi.org/project/bookery-cli/) only. Older releases do
not get backported fixes, so upgrade to the latest version first:

```bash
uv tool upgrade bookery-cli
```

## Reporting a Vulnerability

Please do not open a public issue for a security problem. Use GitHub's
[private vulnerability report form](https://github.com/JoeCotellese/bookery/security/advisories/new)
instead. Only the maintainer and people added to the report can see it.

Include:

- The Bookery version (`bookery --version`) and your operating system
- What an attacker could do, and what they need to do it
- Steps to reproduce, with a sample file if the problem involves one

Bookery is maintained by one person, so response times vary.
