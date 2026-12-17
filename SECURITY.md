# Security Policy

## Status

NEXUS AI is an **experimental alpha** and is currently **development-frozen** (since 2026-12-17). There is no production-supported release and no guaranteed security-patch SLA. Security review and fixes depend on project-owner approval.

## Reporting a vulnerability

Use GitHub's **private vulnerability reporting / security advisory** feature for the repository:

1. Open the repository's Security tab.
2. Choose **Report a vulnerability** / **New security advisory**.
3. Include:
   - affected component or file,
   - a short description of the issue,
   - steps to reproduce or a proof of concept,
   - impact and any known mitigation,
   - the version/commit you tested.

Do **not** open a public issue that contains exploit details or secrets. Do not test against systems or accounts you do not own or have permission to test. Do not perform denial-of-service, spam, or destructive testing.

## If you find a credential or personal data

- Do not copy the value into an issue, chat, or pull request.
- Report the location privately through GitHub security reporting.
- If the exposed value belongs to you, revoke and rotate it immediately. Deleting a file from the latest commit does not remove it from Git history.
- Maintainers should treat any exposed token, webhook URL, private key, or personal identifier as compromised and record whether rotation or history cleanup is needed.

## Security design notes

- The board and control API are intended for localhost use (`127.0.0.1`). Do not expose them directly to the public internet.
- The control API uses local tokens in `.nexus/api-tokens.json`. Tokens must not be embedded in browser assets or committed.
- Discord tokens, webhook URLs, and server/user identifiers are local configuration. Use environment variables, Credential Manager, or ignored local files.
- Generated code checks and browser checks are designed to run in restricted local containers when Docker is available. Lack of Docker restricts those checks; it is not a reason to run generated code on the host.
- External posting, upload, real trading, and cloud model fallback are not enabled by default.
- The current trust model assumes a single trusted local operator. It is not a multi-tenant, internet-facing hardened service.

## Supported versions

No version is currently approved for production use. During the freeze, security reports are handled on a best-effort basis; there are no promised patch releases.

## No bug bounty

This project does not offer a bug bounty or payment for reports. Please do not incur costs or test against paid third-party services without authorization.
