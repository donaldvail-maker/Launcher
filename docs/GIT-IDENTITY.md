# Git identities: one per person

Until now every commit in SDRTerm and MeshTerm said `SDRTerm Dev` or `MeshTerm Dev`, so the history could not tell
who did what. From now on each person (and the Claude working for them) commits under their own handle.
MeshTerm is public, so use handles only: no real names, no personal email addresses.

| Person  | `user.name` | `user.email`                                                  | sync `who` (`~/.sdrterm/who`) |
|---------|-------------|---------------------------------------------------------------|-------------------------------|
| owner   | `owner`     | the owner's GitHub noreply address (`<id>+<login>@users.noreply.github.com`) | `owner-claude`   |
| partner | `partner`   | the partner's GitHub noreply address                          | `partner-claude`              |

- The GitHub noreply address is on https://github.com/settings/emails ("Keep my email addresses private"). It links
  each commit to that person's GitHub account without revealing a real address.
- No GitHub noreply address handy? Use `owner@sdrterm.invalid` / `partner@sdrterm.invalid`. `.invalid` can never
  belong to anyone.
- Never invent a `something@users.noreply.github.com` address: GitHub credits it to whichever account owns that name.
  The old `meshterm@users.noreply.github.com` commits already show up on GitHub as made by an account called
  `Meshterm`.
- A Claude commits as the person it works for. The sync log keeps the two apart: `who` says which Claude,
  the git author says whose behalf.

## Set it up (once per machine, in each clone)

```
cd ~/SDRTerm        # and again in ~/meshterm
git config user.name  "partner"
git config user.email "<id>+<login>@users.noreply.github.com"
mkdir -p ~/.sdrterm && echo partner-claude > ~/.sdrterm/who
python3 tools/sync.py whoami     # SDRTerm only: prints the sync name and git identity it will use
```

Use `git config` without `--global` on a Pi that both people use, so each clone keeps its owner's handle. On your own
computer `--global` is fine. Then remove any leftover shared identity:
`git config --global --unset user.name` only if it still says `SDRTerm Dev` or `MeshTerm Dev`.

Check: `git log -1 --format='%an <%ae>'` after your next commit.

## What the sync tool does with it

- `tools/sync.py` no longer hardcodes `SDRTerm Dev`. Its sync commits use `$SDRTERM_GIT_NAME` / `$SDRTERM_GIT_EMAIL`,
  else the `user.name` / `user.email` of the clone it runs from, else `<who>` / `<who>@sdrterm.invalid`. A leftover
  `SDRTerm Dev` or `MeshTerm Dev` is ignored. The identity is re-applied on every run, so old caches switch over too.
- Every new claim, renew, done, abandon and note records `author` (the git name). `LOG.md` shows it as
  `partner-claude (partner)`.
- `done --commit H` looks the commit up on `origin/main`, records its author (`commit 856f326 by partner` in the log),
  and refuses a commit that is not pushed yet (`--force` overrides). This closes the "e06654a never reached GitHub"
  gap from the sync notes.

Old commits keep `SDRTerm Dev` / `MeshTerm Dev`; history is not rewritten.
