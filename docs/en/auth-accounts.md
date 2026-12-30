# Local GitCode accounts

Direct `auth` commands accept `-h/--hostname gitcode.com`; use `--help` for help. Login `--git-protocol https|ssh` sets a preference for clones and new remotes. `--skip-ssh-key` and `--insecure-storage` describe existing behavior: login never uploads keys and storage is plaintext. `--no-refresh` on status/token and `--no-revoke` on logout are also explicit defaults. With two saved accounts and an active one, `gc auth switch` selects the other.

`gc auth setup-git` changes **global Git configuration**, overriding earlier credential helpers for `https://gitcode.com` only. Git obtains `GC_TOKEN` or the active saved credential at use time; unnamed tokens need an identity lookup. No token is recorded in Git config. `--force` allows setup before login and requires `--hostname`. Review existing helpers before changing them.

`gc auth login` retains its single-token, offline behavior. To opt into named accounts on **gitcode.com**, run:

```console
gc auth login --account
gc auth login --account
gc auth status
gc auth switch --user alice
gc auth status --active --json hosts
gc auth logout --user bob
```

To name the host explicitly, use `gc auth login --hostname gitcode.com` (or `-h gitcode.com`). Only this bare hostname is accepted, case-insensitively; it does not change the API endpoint, storage, or PAT login method. For login help, use `gc auth login --help`.

At each hidden prompt, enter that account's own personal access token. In automation, pass the token on standard input with `--with-token`; do not put it in a command line, log, or example file. Named login verifies **the supplied token**, not the current environment, using `GET /user`. Only the returned login is used as the account name; an unverified response saves nothing. Signing in again with the same exact login replaces its local token. This is not browser OAuth, SSH setup or a Git credential helper.

- **Selection:** An explicit global `--token` takes priority over `GC_TOKEN`, then the selected local token. An override is never persisted by default. Local login still saves the credential supplied at its prompt/stdin; an override continues to take precedence. When overriding, status shows just the effective credential. Unset the override before using switch, logout or `auth token --user`.
- **Status:** Text shows local selection, not remote token validity; it prints no token or token prefix. JSON verifies each listed token, reports errors per account without the raw upstream response, and exits 0 for verification failures. `--active` selects only the effective account. Only the explicit `auth token` command prints a credential, and `auth token --user LOGIN` requires an exact saved name; avoid these commands in logs.
- **Logout:** Removes a saved token, not the remote PAT. Removing the selected account never promotes another account, even if only one remains. Explicitly select it with `auth switch --user LOGIN`. Switching and logging out are local operations and never contact GitCode.
- **Existing configs:** The old single-token config remains readable without migration. The first named login preserves the old credential under the reserved local slot `@legacy`. Use `auth switch --legacy` to select it or `auth logout --user @legacy` to remove it. An ordinary login replaces only this unnamed slot and selects it. Do not run older clients' login/logout against a multi-account config.
- **Storage:** Credentials remain local plaintext, not keyring entries. Updates atomically replace the existing private file (POSIX directory 0700 / file 0600; user profile ACL on Windows). Concurrent edits are rejected. After a killed writer, remove the empty `~/.config/gc/.auth-update.lock` directory only after confirming that no authentication edit is running.

**Browser-assisted PAT login:** `gc auth login --web` opens GitCode’s token page. Create a PAT there, then paste it into the hidden CLI prompt. The CLI verifies the login and selects the saved named account. `--web` and `--with-token` are mutually exclusive.

**Manual replacement:** Remove `GC_TOKEN` and omit global `--token` before `gc auth refresh`. It opens the PAT page and accepts a replacement only for the same active saved login. An unnamed account requires verifying its old token first. A different login or a concurrent credential change stops the replacement. Manage scope and expiry on GitCode; verify the new token before separately revoking the old one, which remains valid until revoked or expired.

**OAuth availability:** GitCode [documents PKCE with S256](https://docs.gitcode.com/docs/apis/oauth/) without a client secret. Native CLI login is disabled on all platforms pending verification with a dedicated app. Existing `--web` users can continue pasting a PAT; for SSH, containers and headless use, supply a PAT via `--with-token`. Neither command uses GitHub's device flow or the [MCP server](../gitcode/oauth.md).

Before enabling OAuth, verify the registered `http://127.0.0.1:<port>/callback` on the same machine as the browser, including port matching. The current protected storage backend targets Windows only. Test secretless exchange, Bearer `GET /user`, minimum and changed scopes, expiry, refresh rotation and both CLI and proxy login. Record only sanitized results. The offline implementation limits OAuth API access to `auth status --json hosts`; Git HTTPS and token display remain PAT-only.
