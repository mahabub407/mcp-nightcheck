# mcp-nightcheck

Run it before you leave an AI agent working on its own. It tells you which of
your MCP sign-ins will end before the job does.

```
$ mcp-nightcheck --until 08:00
mcp-nightcheck  from now until Thu 08:00 (10h 00m)

  [STOPS]  tickets  (Claude Code)
           Its sign-in ends at Thu 02:10, and it can't renew.
           > Sign in again shortly before the run: claude mcp login tickets
           > Then run this check again. If it still says this, sign-ins there
             are shorter than the run.
  [check]  design  (Cursor)
           The server offers renewal, but the sign-in can't be seen: Cursor
           encrypts it or keeps it where other programs can't read it.
           > Cursor users reported tool calls that keep an old sign-in after a
             renewal: forum.cursor.com/t/160637 (May 2026). Switching the
             server off and on clears it.
  [ok]     wiki  (Claude Code)
           Its sign-in ends at 22:41 and can renew.

1 will stop, 1 to check, 1 ok   (2 local servers not checked)
```

The exit code is `1` when something will stop, so a script can refuse to start:

```
mcp-nightcheck --hours 8 && ./start-the-overnight-job
```

## Why

A remote MCP server signs you in for a limited time. Most apps then renew the
sign-in quietly. That fails when the server never handed out anything to renew
it with, and you find out in the morning. A Descript user
[reported this in August 2026](https://feedback.descript.com/feature-requests/p/mcp-server-oauth-issue-refresh-tokens-currently-forces-full-re-auth-every-8-hour):
sign-ins of about 8 hours, no renewal, and a new browser sign-in each time.

Servers are allowed to do that. The MCP guidance on renewal says that apps
[must not assume](https://modelcontextprotocol.io/seps/2207-oidc-refresh-token-guidance)
they'll get a renewal token.

## Install

It isn't on PyPI yet, so install it from GitHub:

```
pipx install git+https://github.com/mahabub407/mcp-nightcheck
```

Python 3.9 or newer, with no other packages. Reading Codex settings needs
Python 3.11 or newer.

## Use

```
mcp-nightcheck [options] [settings files]
```

With no files, it reads the settings it knows of for each app, and the ones in
the current folder.

| Option | What it does |
|---|---|
| `--hours N` | How long the run lasts. The default is 10. |
| `--until HH:MM` | When the run ends, in 24-hour time. |
| `--app NAME` | Only this app, such as `"Claude Code"`. Repeatable. |
| `--offline` | Don't contact any server. |
| `--strict` | Exit with `1` for a `check` result too. |
| `--quiet` | Hide the servers that are ok. |
| `--json` | Print JSON. |
| `--timeout S` | Seconds to wait for a server. The default is 10. |

Exit codes: `0` nothing will stop, `1` something will, `2` the check couldn't run
or couldn't read one of the settings files.

## What it can see

| App | Servers | When the sign-in ends |
|---|---|---|
| Claude Code | yes | on Linux and Windows; a Mac keeps it in the Keychain |
| Codex | yes | when it keeps sign-ins in a file, not in the system keychain |
| Gemini CLI | yes | unless it's set to encrypt them |
| `mcp-remote`, started by any app | yes | yes |
| Cursor, VS Code, Windsurf, Kiro, Cline, Zed | yes | no |
| Connectors added on claude.ai or chatgpt.com | no | no |

Where it can't see the sign-in, it asks the server whether it offers renewal and
says `check`. It never guesses `ok`.

It also reads the end time inside a token that you pasted into the settings,
when the token is a JWT.

## What it does with your sign-ins

- It reads the app's own sign-in files on this computer, takes the end time and
  whether a renewal token is there, and drops the rest.
- It never prints, copies, renews or sends a token or a key. Renewing one here
  could sign the app out, because many renewal tokens work only once.
- It changes no file.
- To a server, it sends what an app sends before you sign in: an MCP
  `initialize`, a `tools/list`, and requests for the public sign-in details. It
  leaves out your keys and anything after `?` in the address.
- It doesn't let a public server point it at addresses on your own network by
  naming them. It doesn't check where a public name leads.

## What it can't tell you

- `can renew` means that a renewal token is there. The server can still refuse
  it: some have their own time limit, and an administrator can end a sign-in.
- It doesn't test the app. On Dec 30, 2026, Claude Code 2.1.358 renewed an ended
  sign-in correctly on our test server, even with six copies starting at once,
  and so did Codex 0.180.0 on its own. A session that stays open all night
  wasn't tested, and there are open reports about
  [Claude Code](https://github.com/anthropics/claude-code/issues/116871),
  [Codex](https://github.com/openai/codex/issues/17265) and
  [VS Code](https://github.com/microsoft/vscode/issues/345774).
- A fixed key can be withdrawn or run out without showing an end date.

## Keeping sign-ins fresh

This tool only warns. These renew sign-ins for you, when the server allows it:

- [mcp-remote](https://github.com/punkpeye/mcp-remote) runs between one app and
  one server.
- [MCPProxy](https://github.com/smart-mcp-proxy/mcpproxy-go) runs in the
  background and shares one sign-in between all your apps.

## Try it

```
python tools/authserver.py --mode no-refresh --ttl 28800
```

That starts an MCP server on this computer with sign-ins that last 8 hours and
can't renew. Add `http://127.0.0.1:8765/mcp` to an app, sign in, and run
`mcp-nightcheck`. The other modes are listed at the top of the file.

## Develop

```
python -m pip install pytest
python -m pytest -q
```

`tests/test_real_apps.py` signs the real Claude Code, Codex and mcp-remote in to
the test server and checks the result. It needs Linux and Node.js:

```
MCP_NIGHTCHECK_REAL=1 python -m pytest -q tests/test_real_apps.py
```

## License

MIT. See [LICENSE](LICENSE).
