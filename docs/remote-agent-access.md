# Debug another computer using your own model

You can give one Flash agent access to a second computer, even a headless
Linux machine with no display, Ollama, or inference model installed.

1. On the computer you want to debug, run Flash as your regular, non-root
   OS user. Start the headless web host with `flash --run --lan`. Use a
   trusted private network (for example, your private Tailscale network).
2. Open that Flash's **Settings → Security → Remote agent access** and choose
   **Inspection only** or **Terminal and files**. On a headless machine you
   can instead run `flash remote-agent inspect` or
   `flash remote-agent terminal` and confirm the prompt.
3. In your normal Flash, open **Flash servers / Computers** and add the
   destination's authenticated Flash link. Sign in as the destination owner.
   Never paste the sign-in token into an agent chat. Do not enable access on
   an untrusted or publicly exposed host.
4. Ask: “Give an agent access to my Linux server to inspect the app's logs
   and debug it. Use the model here.” If you only need inspection say
   “read-only”. You can name an existing project on the destination.
5. Review the permission prompt showing the computer, task and access level.
   The model continues to run on your usual computer. Remote commands run on
   the other computer, and their outputs return to your model. Commands
   still observe the destination's sandbox, rules, and both computers'
   approval modes. In Ask first mode, open the destination Flash browser
   page to answer its command approvals. It does not need a local GUI.

## Quick directory and shell commands

You don't need to start another agent to list a computer's files. Say
“ls on Agent1” or “what's Agent1's working directory?” Flash can directly
return the destination's directory and sorted entry names without a shell
or a model on that machine. A read-only agent can do the same with
`remote_list_directory`; use it for ls and pwd. A truncated listing is
explicitly marked.

The destination's **Terminal and files** setting is a maximum permission,
not the scope of every grant. An inspection-only grant never gets a shell.
If you explicitly want a shell command, say which command and computer,
and Flash requests a separate terminal grant. When the owner is in actual
UltraAuto mode on the source, an enabled, authenticated destination does
not cause another source-side access prompt. The destination's own Ask
First approvals or stricter standing rules still apply; if it needs an
answer, open that computer in Flash servers.

## Optional graphical desktop access

If the destination has a GUI session, enable its usual **Computer Use**
setting as well as **Remote agent access → Terminal and files**. Ask for
an agent to use the remote desktop by name, with a vision-capable source
model. A GUI grant is explicit and separate: normal terminal grants never
receive screenshots. Headless computers remain fully usable for terminal
and file tools; agents cannot claim GUI support where there is none.

The destination's regular Computer Use approval still asks before the
agent gets its screen, mouse or keyboard. Only the authorized source
agent receives its screenshots for the current task. Use a trusted private
network or HTTPS; screenshots are sent to the source agent's chosen model.
Locked screens and protected windows are refused, and stopping or taking
the destination's pointer back also ends its remote grant. No screenshot
is saved as an agent report or added to another chat.

## Stop or revoke access

Stop the agent in the source agent list. Each grant also ends when the
agent finishes, after 30 minutes, when the signed-in browser is signed out,
or if the source disappears. On the destination choose **Off** in the
security setting (or run `flash remote-agent off`) to revoke all grants.

Inspection includes scoped read, grep, glob and system information, no
shell or file changes. Terminal grants allow ordinary shell and scoped
file editing. The default starting folder is the destination's OS user's
home, or the selected project's main folder. File tools enforce that scope;
a shell runs as the destination OS user with normal permissions and is not
a filesystem sandbox unless that computer's own sandbox is enabled. Do not
grant Terminal access on a machine you would not trust the agent to use.

Existing cross-computer delegation (where the requested model itself runs
on the destination) remains unchanged.
