# Host the authenticated MCP service

The repository includes a live HTTP service entry point and reference Linux deployment files. Deploy a single isolated worker behind an HTTPS reverse proxy. An authorised user's MCP client signs in to Entra and calls `https://your-host/mcp`; the backend checks the user's roles and protected mailbox policy before using its own Exchange certificate.

With `approval_mode: "policy"`, a matching routine request can be planned and applied directly in the conversation. Optional review mode uses a separately authenticated reviewer. Hosting does not require a terminal approval for every routine change.

No host, DNS record, certificate, tenant app or cloud resource has been deployed by adding these files. The unit and proxy configuration are reviewable templates. Complete [CONNECT_EXCHANGE.md](CONNECT_EXCHANGE.md), including actual tenant scope validation, before enabling writes.

## Deployment boundary

Use a maintained Linux system with Python 3.11+, PowerShell 7.6+ and one explicitly pinned ExchangeOnlineManagement version. The reference target is Ubuntu 24.04 with systemd and Caddy; the example module pin is 3.10.1. Check the [Microsoft compatibility matrix](https://learn.microsoft.com/en-us/powershell/exchange/exchange-online-powershell-v2?view=exchange-ps) for the exact selected OS/runtime combination.

| Component | Ownership and access |
| --- | --- |
| MCP client / AI workstation | Contains the public HTTPS endpoint and its own OAuth configuration. Has no backend PFX/password or service filesystem access. |
| TLS proxy | Runs separately from the MCP worker; owns the public listener and TLS configuration. Forwards bearer tokens to the loopback service for validation. |
| `/opt/mcp-m365` | Root-owned installed code and Python environment. Worker cannot change them. Use a non-editable installation of the reviewed release and locked dependencies. |
| PowerShell and system modules | Root-controlled installation. Avoid worker-writable module or executable search paths. |
| `/etc/mcp-m365` | Root-owned service configuration, policy and source credential files. No access for the AI/client account. |
| `/var/lib/mcp-m365` | Worker-owned private state, mode `0700`. SQLite is operational state and a local audit copy. |
| Journal / external audit collector | Managed independently of the worker, with access and retention owned by the service/security team. |

The worker must run as a dedicated account, not root and not the account running an AI client with shell access. Do not give that account `sudo`, container administration, permission to modify its unit/proxy, or access to unrelated credentials. Application policy cannot protect Exchange credentials from another program that already runs as the credential-holding worker.

Live `serve`/stdio and local administrative CLI paths are blocked. Use `shared-mailbox-mcp serve-http` for the backend and the public HTTPS endpoint for callers. The `demo` command and local synthetic stdio service remain suitable for development without production credentials.

## Install the reviewed code and service identity

Provision the runtime and place the reviewed repository tree, including `pyproject.toml` and `uv.lock`, directly in `/opt/mcp-m365`, owned by root. Synchronise its dependency lock into `/opt/mcp-m365/.venv` without development dependencies or an editable installation. This matches uv's [default project environment](https://docs.astral.sh/uv/concepts/projects/layout/#the-project-environment) and the supplied unit's `ExecStart`. Use an installed system Python whose real interpreter remains readable/executable under the unit's `ProtectHome=true`; a virtual environment pointing into an administrator's home directory will fail.

Create the dedicated system account and private configuration directories using your host-management process. For a new reference host, an administrator can use:

```sh
sudo useradd --system --user-group --home-dir /var/lib/mcp-m365 --shell /usr/sbin/nologin mcp-m365
sudo install -d -o root -g root -m 0755 /opt/mcp-m365
sudo install -d -o root -g root -m 0700 /etc/mcp-m365
sudo install -d -o root -g root -m 0700 /etc/mcp-m365/credentials
```

Adapt this for an existing account or managed image; do not recreate or reset an account already used elsewhere. After placing the reviewed code there, the reference Ubuntu 24.04 install command is:

```sh
sudo env UV_PROJECT_ENVIRONMENT=/opt/mcp-m365/.venv uv sync \
  --project /opt/mcp-m365 --locked --no-dev --no-editable \
  --python /usr/bin/python3.12 --no-python-downloads
```

Use your approved installed `uv` executable and system Python path. The explicit project-environment setting prevents a different installer environment from redirecting the installation elsewhere. The `--no-editable` option installs the package into the environment, as described in [uv's sync documentation](https://docs.astral.sh/uv/concepts/projects/sync/#editable-installation). Keep the code tree and environment root-owned, with traversable/readable directories and files for the service account and no group/other write access; typical code modes are `0755` for directories/executables and `0644` for ordinary files. These code permissions do not apply to the private credentials or state below.

The supplied unit creates `/var/lib/mcp-m365` privately. Before activation, confirm the installed executable is `/opt/mcp-m365/.venv/bin/shared-mailbox-mcp` and that the worker cannot modify its Python package, bundled bridge or PowerShell module files.

The filesystem checks reject symlink credential paths, group/world-readable secrets, hard-linked credential files and unsafe ancestor directories. A live checkout under a shared writable workspace can fail deliberately even when its individual files look private. Install it under trusted paths instead of weakening those checks. Existing state permissions are validated, not silently repaired. Installed code may be world-readable as long as unauthorised users cannot modify it.

## Provide policy and credentials through systemd

Review [deploy/mcp-m365.service](../deploy/mcp-m365.service). It starts one non-root worker, uses umask `0077`, makes the installed system read-only to the worker, restricts privilege changes and directs structured audit output to the journal. The worker retains the network access needed for Entra signing keys and Exchange. No restrictive .NET-incompatible executable-memory rule has been added.

Install the tenant-approved PFX, password and policy at these source paths, owned by root with mode `0600`, using your secret-management/configuration-management process:

```text
/etc/mcp-m365/credentials/exchange.pfx
/etc/mcp-m365/credentials/exchange-password
/etc/mcp-m365/policy.json
```

The password file contains UTF-8 text, optionally ending in a single newline. Do not use command-line arguments or shell history to write its content. Keep real policy details and credentials out of the public repository. The policy example uses fake IDs and cannot be used unchanged.

The unit's `LoadCredential=` directives supply private, read-only service copies. Its `Environment=...%d/...` settings pass only file paths to Python and PowerShell. `%d` is expanded by systemd in the unit; it is not a shell substitution or an `EnvironmentFile` variable. See [systemd execution/credential settings](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#Credentials). The worker reads these service copies, not the root-only source files. Verify that the service copies are regular files owned by root or the worker, have no group/other access or extra hard links, and that their real parent paths are not symlinks or writable by untrusted users. Validate this on the actual host without displaying file contents. Rotate source credentials and restart through the approved deployment process; a running service retains its current credential copy until restart.

Create `/etc/mcp-m365/service.env` as root-owned mode `0600`. It contains non-secret IDs, scopes and runtime settings, not token/password contents. Replace all example IDs and domains:

```dotenv
MAILBOX_MCP_ENABLE_WRITES=false
MAILBOX_MCP_AUTH_TENANT_ID=11111111-1111-4111-8111-111111111111
MAILBOX_MCP_AUTH_AUDIENCE=55555555-5555-4555-8555-555555555555
MAILBOX_MCP_AUTH_CLIENT_IDS=66666666-6666-4666-8666-666666666666
MAILBOX_MCP_PUBLIC_URL=https://mcp.your-domain.example/mcp
MAILBOX_MCP_ALLOWED_MAILBOXES=finance@example.com
MAILBOX_MCP_ALLOWED_USER_DOMAINS=example.com
EXO_ORGANIZATION=your-tenant.onmicrosoft.com
EXO_APP_ID=77777777-7777-4777-8777-777777777777
EXO_MODULE_VERSION=3.10.1
EXO_PWSH_PATH=/usr/bin/pwsh
EXO_TIMEOUT_SECONDS=120
```

The unit supplies the live mode, bind address, port, state and credential paths. Do not duplicate or override those fields in `service.env`. The old password-in-environment setting is rejected. Review the app IDs carefully: the MCP API audience, OAuth client and Exchange backend are distinct registrations, and the expected tenant must also match the protected policy and actual Exchange session metadata.

After the reviewed package and configuration are in place, install and statically validate the unit:

```sh
sudo install -o root -g root -m 0644 deploy/mcp-m365.service /etc/systemd/system/mcp-m365.service
sudo systemd-analyze verify /etc/systemd/system/mcp-m365.service
sudo systemctl daemon-reload
```

Those commands are deployment instructions; adding the template to the repository has not run them on a host. Start the service only when its identities, scope, credentials and audit routing are configured.

## Terminate HTTPS at the reverse proxy

Use [deploy/Caddyfile.example](../deploy/Caddyfile.example) as the site configuration. Replace `mcp.your-domain.example` with a domain you control, point its DNS at the proxy and configure the network paths required for certificate issuance. The `.example` name is a placeholder and will not receive a public TLS certificate. Set `MAILBOX_MCP_PUBLIC_URL` to the matching HTTPS URL ending exactly `/mcp`.

The template forwards the full site to `127.0.0.1:8000`, preserving `/mcp`, the OAuth resource-discovery routes and authenticated review/reconciliation endpoints. It caps request bodies at 32 KiB. Keep `Authorization` available to the backend for token verification, and do not enable token, request-body or `log_credentials` logging. Caddy's [reverse proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy), [request body limit](https://caddyserver.com/docs/caddyfile/directives/request_body) and [automatic HTTPS](https://caddyserver.com/docs/automatic-https) documentation cover these settings.

The template disables Caddy's local administrative API, so apply its configuration changes with the managed service restart workflow rather than `caddy reload`. Keep the Caddy service and configuration outside the MCP worker's control. Review the [admin option](https://caddyserver.com/docs/caddyfile/options#admin) if your existing proxy uses a separately protected administrative socket instead.

Validate the final proxy configuration with the installed Caddy release before activating it:

```sh
sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
```

Expose HTTPS only through the intended ingress; do not publish port 8000 or bind Python to `0.0.0.0`. The service independently restricts its bind address to loopback and checks configured hosts/origins. TLS, correct DNS and the protected reverse proxy are deployment requirements, not properties that a public GitHub repository provides.

## Validate authentication, policy and tenant enforcement

Start with `MAILBOX_MCP_ENABLE_WRITES=false`. `/health` reports process availability only; a successful health response does not prove certificate validity, Exchange permissions or OAuth client interoperability.

Complete the authenticated read/plan and rejection checks in [CONNECT_EXCHANGE.md](CONNECT_EXCHANGE.md). Validate an actual selected PowerShell/module build with the tenant, including both in-scope capabilities and denial of the backend app's out-of-scope grant attempts. Only then enable writes, restart, create a fresh plan and test one controlled ask-and-do grant.

The HTTP implementation uses Entra bearer access tokens issued for the MCP API. It is not a cookie session, shared static API key, network-IP allowlist or client-supplied actor string. The optional approval/reconciliation endpoints require the review role and the mailbox policy's approver membership, and review is tied to the exact plan digest. Routine policy approval remains automatic for the configured combinations.

A successful token validation does not prove every MCP client's OAuth implementation is compatible. Test acquisition of `api://API_APPLICATION_ID/Mailbox.Access`, the registered redirect URI, role assignments and expiry/renewal with the exact client version you intend to use. Never copy access tokens into repository issues or troubleshooting chat.

## Optional authenticated review and reconciliation client

Routine policy-mode work uses the signed-in MCP connection and needs no approval CLI. For a mailbox using `approval_mode: "review"`, install this package on the reviewer's workstation and run the optional remote client there. That workstation needs only the public service URL, tenant/API/client IDs and the reviewer's Microsoft sign-in; it must not receive the backend certificate, password, private policy or state directory.

Register a public desktop review client without a client secret, with delegated access to `api://API_GUID/Mailbox.Access`. Register **`http://localhost`** for MSAL Python's interactive loopback redirect; the supplied OpenCode configuration instead uses **`http://localhost:19876/callback`**. The two clients need their respective redirect registrations. See [MSAL Python interactive sign-in](https://msal-python.readthedocs.io/en/latest/#msal.PublicClientApplication.acquire_token_interactive). Add the review client ID to the service's `MAILBOX_MCP_AUTH_CLIENT_IDS`, and give the reviewer `M365.Read` and `M365.Approve` plus membership in the mailbox's policy `approvers` list.

From a workstation checkout whose environment has already been synchronised, replace every placeholder and run:

```sh
uv run --locked --no-sync shared-mailbox-mcp approve-remote PLAN_ID \
  --server https://mcp.your-domain.example/mcp \
  --tenant TENANT_GUID \
  --client-id PUBLIC_REVIEW_CLIENT_GUID \
  --audience API_GUID
```

Each invocation opens interactive Microsoft sign-in, retrieves the plan from the authenticated service and asks the reviewer to confirm its exact contents. The client submits the returned `plan_digest`; review mode requires a different user from the requester. This approves the plan only; an authorised executor then applies it through MCP.

For a completed attempt in `needs_review`, inspect actual Exchange state and preserve the evidence, then use:

```sh
uv run --locked --no-sync shared-mailbox-mcp reconcile-remote PLAN_ID \
  --server https://mcp.your-domain.example/mcp \
  --tenant TENANT_GUID \
  --client-id PUBLIC_REVIEW_CLIENT_GUID \
  --audience API_GUID \
  --reason "Checked current Exchange access against the recorded attempt; incident IT-1234."
```

Reconciliation rereads access, records the decision and releases that unresolved target claim; it does not add or remove Exchange grants. It remains subject to the current policy and reviewer identity. It cannot recover a plan left in `applying`, including after a worker crash or restart; see the recovery limitation below.

## Audit, limits and recovery

Live audit records include the authenticated principal, plan events and results. The local SQLite copy is writable by the service account and is not independent evidence. The service also emits structured JSON records on stderr; the supplied unit routes them to the system journal, whose storage is outside the worker's write authority. Raw bearer tokens, certificate/password contents and provider diagnostics are not intended audit fields.

Configure persistent journal storage, capacity, forwarding, alerting and retention under a separate administrative role. Forward to your organisation's collector or other protected evidence store before routine use. The unit alone does not establish remote delivery, immutable storage or a retention period. Validate that a representative plan/apply event arrives at the collector and that the worker cannot alter retained records. Limit access because mailbox/user identifiers and request reasons are operationally sensitive. Correlate service evidence with your tenant's Exchange audit records where available.

Use **one service process and one private SQLite state directory per deployment**. Do not start multiple workers, replicas or separate state directories for the same workload: process limits and grant coordination are not a distributed deployment design. Apply claims are persisted and target-specific; a crash, uncertain write or unverified partial result keeps the target blocked pending controlled recovery. Never delete state merely to clear an unresolved grant.

Current limits include two simultaneous PowerShell invocations, 32 KiB invocation input, 256 KiB stdout, 64 KiB stderr and a bounded invocation timeout. Output is bounded while being collected; stderr is discarded rather than exposed to callers. The HTTP layer also limits body size, active requests and request rate. Its peer-rate limit sees the local proxy as the peer, so clients behind one proxy share that budget. Plan capacity and audit capacity intentionally fail closed; configure an archive/retention runbook before reaching those limits.

For a completed attempt recorded as `needs_review`, an authorised recovery operator can inspect actual Exchange access and use `reconcile-remote` as described above. Do not automatically retry an uncertain write.

**A crashed worker can leave a plan permanently in `applying`. Restarting the service does not clear that status or its target claim, and `reconcile-remote` continues to refuse it after restart. This release has no supported command to recover an orphaned `applying` plan.** Stop the service and verify that its PowerShell children have stopped. Preserve a protected copy of the SQLite state and associated files, capture current Exchange permissions through an authorised administrator, and retain the external audit evidence. Involve the maintainer and service owner to agree a separately reviewed offline state-recovery procedure while the service remains stopped. Until that procedure is available, treat the case as an unsupported operational recovery and keep the affected target blocked. Do not discard the database, switch to a fresh state directory or blindly change statuses/claims to resume grants.

During an incident, disable writes or stop the service as appropriate and preserve evidence. Removing the service's credential or stopping its process prevents future use but does not revoke existing mailbox grants; an Exchange administrator must perform any required manual revocation. Rotate compromised credentials and review the tenant-side app roles and recipient scope before restoring service.

Back up private state with access controls appropriate for user identifiers and approvals, and test restoration while the worker is stopped. Restart with the reviewed code, policy and credential set; investigate unresolved plans before accepting further writes. After dependency, module, policy, identity or host changes, rerun the tests relevant to that changed boundary.

## GitHub Pages and other hosting choices

GitHub Pages can publish documentation or a labelled synthetic demonstration. It cannot run this Python service, SQLite coordination or the PowerShell Exchange adapter; real administration still needs the backend above. See [What is GitHub Pages?](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages).

A container or managed hosting platform can be used only after recreating the same identity, private credential mount, protected policy/code, TLS, single-worker state and independent audit boundaries. This repository does not include a validated container/managed-identity deployment. Moving the files to a cloud platform does not automatically implement those controls.
