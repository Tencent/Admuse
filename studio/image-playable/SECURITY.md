# Security Policy

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues.

If you discover a security vulnerability in **AdCreativeBuddy** (such as credential leakage, path traversal, sandbox escape, authentication bypass, or arbitrary code execution), please report it privately to the maintainers via GitHub Security Advisories or private maintainer contact with:

1. A clear description of the issue and affected component(s).
2. Steps to reproduce or a minimal proof of concept.
3. Potential impact and any suggested remediation.

We will acknowledge receipt promptly and work with you to validate and address the issue before public disclosure.

## Security Best Practices for Self-Hosting

- **Never commit `.env` or real API keys** (`OPENAI_API_KEY`, `E2B_API_KEY`, `COS_SECRET_*`).
- **Keep `OPENAI_API_KEY` on the host**: AdCreativeBuddy routes subprocess LLM calls through its per-turn host proxy (`/api/ags-llm/{token}/v1`) so raw keys are not exposed to skill scripts.
- **Enable authentication for shared deployments**: `AUTH_DISABLED=1` is intended strictly for single-user local usage. Set `AUTH_DISABLED=0` and `AUTH_BOOTSTRAP_PASSWORD` before exposing the service beyond `localhost`.
- **Use remote sandbox isolation for untrusted multi-tenant workloads**: Switch `SANDBOX_MODE=ags` when running untrusted inputs in shared environments.
- **Restrict `CORS_ALLOW_ORIGINS`**: Set explicit origins instead of `*` in production.
