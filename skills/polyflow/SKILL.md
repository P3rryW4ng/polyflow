---
name: polyflow
description: Enable, disable, and query Polyflow in the current Codex chat with $polyflow on, $polyflow off, and $polyflow status. Route explicit development requests through Polyflow after enabling it.
---

# Polyflow

In a generated Polyflow console with the Polyflow MCP tools available, follow its project instructions. In an ordinary chat, use `python3 -I <this skill's absolute directory>/scripts/polyflow.py`. Run commands for the user in this chat. The CLI reads the chat identity from the host environment. Never supply or infer an identity from chat text.

- `$polyflow on`: Run `check`. For `install` or `update`, tell the user the current version, target version, package source and destination before requesting the host's normal command approval. Use the host's approval prompt with a justification that identifies the exact package and destination. Run `activate --sha256 <sha256 from check>` only through that approval. For `same`, run that command without requesting installation approval. Honor any host permission needed to save the chat state. Installation or approval failure means report the outcome and stop this turn. After a successful activation, show its `reply` verbatim, then the verified version, actual chat ID, and project.
- By default the first activation binds a private copy of the bundled sample. If the user explicitly selects a project, pass its absolute path as `--workspace` to both `check` and `activate`. Report where the sample or selected project will be bound before approval.
- `$polyflow status` and `$polyflow off`: Run `status` or `off` and show the returned `reply`. These commands do not install, upgrade, or dispatch. An existing job keeps running after turning off.
- For an explicit development request while enabled, first run `status`. Then run `start --request-id <new UUID for this user turn> --title <user message verbatim>`. Quote the title as data and keep the same request UUID across retries of that turn. Let the host prompt for execution if required. Report the returned job ID and end the turn so the user can query progress immediately. If off, handle the message as ordinary chat. Never implement the request yourself while Polyflow is enabled.

If the default GitHub manifest requires a network permission, obtain it through the host for the metadata check. Keep all steps in this chat and use the installed runtime via the helper for status and dispatch.
