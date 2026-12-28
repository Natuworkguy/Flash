# Automatic updates

On macOS or Linux with an installed, user-owned standalone Flash host, turn on
**Settings → General → Updates → Automatic updates**, or run:

```sh
flash auto-update on
flash --run
```

Use `flash auto-update status` or `flash auto-update off` to inspect or turn
it off. It follows your existing update channel (releases or selected
development branch), not an arbitrary download URL. Flash checks hourly
while the host stays running.

The installer-created pipx host (including macOS's current
Library/Application Support location), an existing uv tool install,
a non-editable install in a user-owned virtual environment, and a
working pip --user installation are supported. Flash chooses the actual
running interpreter, rather than a different Flash executable found on
PATH. For a regular virtual environment or uv tool it updates the
installed package in place and leaves compatible dependencies and
optional voices installed. Externally managed Python installations,
root-owned files, and editable/source checkouts are not changed by
unattended updates. No sudo, system-Python override, or new package
manager is installed automatically.

Flash downloads the checked commit first and leaves the running software
alone while tasks are active. It waits for chats (including queued turns),
sub-agents and their reports, commands, Spark work, voice sessions,
meetings, installer jobs and remote agent grants to finish. If a failed
turn is waiting for retry, it waits too. A separate Spark keeper also
blocks unattended installation. During the short installation and restart
window, new requests are refused with a retry message rather than
silently accepted and lost. Saved scheduled tasks and waits remain on
disk and continue using their normal scheduling rules.

Flash restarts the host on the same port with the same local/network
settings and sign-in credentials, without opening another window. It
does not checkpoint and replay a live model call or shell command; those
are allowed to finish. Other separately running Flash processes outside
this host are not managed by automatic updates. Use the manual update
for Windows (the installer there needs an exit handoff), a cloned
checkout, or a web session attached to an interactive terminal.
If a download fails, Flash leaves the installed software alone and
checks again later. If installation or restart fails, automatic updates
pause and the existing updater shows the reason so you can recover.
