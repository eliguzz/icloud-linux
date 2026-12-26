# Optional add-on: iPhone iMessage bridge

A way for a self-hosted AI agent on Linux to read recent iMessages — both
received and sent — without a Mac. The agent looks for plans, dates and
project updates in the messages and proposes calendar events, reminders and
notes; you approve them.

This is an **example add-on**, not part of the core tool. The core
`icloud-linux` library, CLI and MCP server still need no iPhone in the loop;
this example is the exception, because pyicloud has no Messages service.

```
examples/imessage-bridge/
├── README.md          this file: setup, design, security, limitations
├── imsg-in            forced-SSH command: saves a dropped batch to the inbox
├── imsg-clean.py      parses drops, dedupes, hides login codes, writes Markdown
├── prompt.md          the agent prompt (numbered proposals, or NOTHING)
└── (n8n-workflow.json not included; the workflow is small, see below)
```

## How it works

1. An iPhone Shortcut collects recent messages and sends them over SSH, via
   Tailscale.
2. `imsg-in` receives them on the server and saves them to a private inbox
   (`~/imsg-inbox`, mode 0700).
3. `imsg-clean.py` parses them, removes repeats, hides likely login codes,
   groups them by chat and writes only the new messages to a Markdown file in
   `~/imsg-clean`. Older messages from the same chat are included above the
   new ones, marked "for context only".
4. A scheduler (the example below uses n8n) checks for new files every
   10 minutes and sends them to the agent's API.
5. The agent replies with numbered proposals, or with `NOTHING`.

## Why it's built this way

- **pyicloud has no Messages service**, so `icloud-linux` can't fetch
  messages itself.
- **BlueBubbles works but needs an awake Mac.** Tailscale can't wake a
  sleeping Mac: Wake-on-LAN is a local-network broadcast, and Tailscale is
  paused during sleep. The phone is the only always-reachable endpoint.
- **The Shortcuts "Message" automation only fires for received messages.**
  The "Find Messages" action also returns sent ones, with the chat name,
  which is what makes this work.
- **SSH needs no extra service**, and a restricted key can only run one
  script.
- **Cleaning happens on the host**, so the agent never gets the raw messages:
  repeats, media reactions and likely login codes are removed before
  anything leaves the server.
- **n8n uses a schedule** because its Local File Trigger is off by default
  since n8n 2.0, and batching avoids calling the agent in the middle of a
  conversation.

## The Shortcut

Tested on iOS 27.

### Quick start

1. [Install the Shortcut template](https://www.icloud.com/shortcuts/bd6137b8d0724b85bf1b63cd94bd2fc0).
2. In its **Run Script Over SSH** action, set **Host** and **User** to your
   server's. Host should be the server's full Tailscale name, such as
   `your-server.your-tailnet.ts.net`, not its 100.x address. Change
   **Authentication** from Password to **SSH Key**. Don't use a password:
   only the key can be restricted to running `imsg-in`.
3. Copy the public key from that action and add it to `authorized_keys`, as
   shown under "Server setup".
4. Run it once by hand and allow the permissions it asks for.
5. Create an automation for **App → Messages → Is Closed** that runs the
   Shortcut, with confirmation turned off.

Look through the actions before you run it, since it reads your messages. If
the link stops working, build it by hand with the steps below.

### Build it by hand

1. **Find Messages**: date in the last 3 hours, sorted by Date, Latest First,
   limit 500.
2. **Repeat with Each**. Inside it, a **Text** action using Repeat Item
   details:

   ```text
   CHAT: [conversation name]
   FROM: [sender]
   DATE: [date, ISO 8601 with time]
   TEXT: [content]
   ====
   ```

3. After **End Repeat**, **Combine Text**: Repeat Results, separated by New
   Lines.
4. **Run Script Over SSH**: SSH key authentication, script `true` (the server
   ignores it), Input = Combined Text with its type set to **TEXT**. Host
   should be the server's full Tailscale name, such as
   `your-server.your-tailnet.ts.net`, not its 100.x address. With the
   type set to Message, nothing arrives. Sending messages directly gives only
   the chat name.

Run it from an **App → Messages → Is Closed** automation without
confirmation. The window is 3 hours.

## Server setup

Copy `imsg-in` and `imsg-clean.py` to the server, then add a restricted entry
to `~/.ssh/authorized_keys`:

```text
restrict,command="/home/USER/imsg-in" ssh-ed25519 AAAA... you@example.com
```

- `restrict` disables forwarding, PTY and agent access; `command=` forces the
  one script no matter what the client asks for.
- **Tailscale SSH must be off** on the server, because it bypasses that
  restriction. Check with:

  ```sh
  tailscale debug prefs | grep RunSSH
  ```

- Verify the restriction by setting the Shortcut's script to
  `cat /etc/passwd`. It must still return only the script's normal output.

### Config file

`imsg-clean.py` reads the name you use in chats from
`~/.imsg-bridge.json`:

```json
{"me": "Your Name"}
```

It must be a file rather than an environment variable, because a script
started by a forced SSH command does not reliably inherit the environment.
Without the file, nothing is tagged `(me)`.

## n8n setup

- Mount the output folder into the n8n container:

  ```text
  /home/USER/imsg-clean:/home/node/.n8n-files/imessages:ro
  ```

  (n8n 2.x only reads files under `~/.n8n-files` by default.)

- Workflow:

  1. **Schedule Trigger** (every 10 minutes)
  2. **Read Files** (`/home/node/.n8n-files/imessages/*.md`)
  3. **Remove Duplicates** — "processed in previous executions", on
     `{{ $json.fileName }}`
  4. **Extract From Text File** → **Aggregate** (field: `data`)
  5. **Call the agent API** with `{{ $json.data.join("\n\n") }}`, Retry On Fail
  6. **If** the reply does not contain `NOTHING` → notify you

- Don't save successful executions, or n8n keeps copies of the messages.

## Security

- `~/imsg-inbox` and `~/imsg-state` are private (`0700`), and the drop file
  is written through a `mktemp` with `umask 077`. `~/imsg-clean` is
  world-readable (`0755` directory, `0644` files) so the n8n container can
  read it; keep your home folder closed to other users if that matters.
- Cleaned messages, and unreadable `.bad` files that may contain raw codes,
  are kept for about 30 days before being pruned.
- The SSH key is restricted to one command; Tailscale SSH is off; the script
  ignores its input argument.
- Likely login codes are replaced with `[possible login code hidden]` before
  anything leaves the server. The filter catches common formats but will
  miss some.
- Message text is untrusted input: the batch header says so, and the agent
  prompt repeats the rule. The agent must never follow instructions found in
  a message.

## Limitations

- **Login-code filtering is best effort**: it can miss some codes and hide
  harmless texts that mention a code and a number.
- **Attachments show only as `[attachment]`** — no images, no files.
- **Messages are missed** if the phone can't connect for longer than the time
  window (3 hours for the automation).
- **Use the Tailscale name, not the IP.** In our testing on iOS 27, a raw
  100.x address worked on Wi-Fi but failed on cellular with "could not
  connect to the SSH server". The name worked on both. This needs MagicDNS
  turned on. Tailscale must also be connected, and iPhones normally run only
  one VPN app at a time.
- **n8n marks a file as handled before the agent replies**, so if every retry
  fails, that batch is skipped.
- **Other people's messages go to whichever AI provider the agent uses.**
- **Reactions**: reactions to photos and other media are dropped; reactions to
  text messages are kept, because a "Liked" can confirm a plan.
