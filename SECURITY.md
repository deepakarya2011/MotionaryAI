# Security policy

## Reporting a vulnerability

Do not open a public issue containing API keys, access tokens, payment details, private project files, or exploit instructions.

Until a private security contact is published, contact the repository owner through GitHub's private vulnerability reporting feature if it is enabled. If it is unavailable, use GitHub's account contact channel to request a private reporting method without including sensitive material in a public post.

Include the affected version, a concise impact description, and safe reproduction information. Redact credentials, personal data, and user project content. Do not test against other users' systems or services.

## Credential handling

AI credentials should be stored in the operating system credential store. Never commit credentials, credential exports, local settings, logs, or `.env` files. If a credential may have been exposed, revoke/rotate it with its provider immediately and remove it from any affected public artifacts; ignore rules do not remove Git history.
