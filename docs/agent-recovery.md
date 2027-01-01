# Resume an interrupted agent

Open **Inbox → Tasks** in Flash's web workspace. If a private, local, read-only
agent has an intact checkpoint after Flash restarts, its result is marked
interrupted and offers **Resume agent**. Confirm this action to continue with
the original local model in Ask First mode. No task is automatically restarted.

Flash writes a private, atomic record before each supported tool starts and
after its bounded output is recorded. Completed tool calls are restored as
historical observations, not repeated. An interrupted read may be run again
after confirmation. The restored agent should check any facts whose current
state matters. The original chat and current access are checked again, and an
exclusive operating-system lock prevents two workers from resuming the same
record.

The first implementation supports ordinary private single-user chats on
macOS/Linux with a local Ollama model (no provider fallback), read-only agents,
and the `get_os`, `get_date`, `read`, `glob` and `grep` tools. File reads
must name an absolute location; project/worktree, remote, shared, team,
incognito and device-originated tasks are excluded. A changed working folder,
unavailable tool, revoked permission, corrupted record, redacted or oversized
output, or an unsupported/uncertain action prevents safe recovery. Such tasks
remain interrupted and must be reviewed manually; Flash does not replay writes,
shell commands, remote grants, external communications or other side effects.
Windows recovery is not enabled yet.

A checkpoint is not an approval and does not restore UltraAuto or permissions.
Deleting or clearing the chat removes its checkpoint. The record is kept
locally with the chat's Flash profile; the owner should treat profile backups
as private. Finished agents continue to appear in the ordinary result panel.
