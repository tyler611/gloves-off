# Targets: refusals and edge cases

Read this when a target refuses or is unusual. Standalone chat text can run outside
Git with a local one-time confirmation. Only the selected text and brief are in
scope. For project reviews run every command from inside the repository
under review; the CLI has no `--repo` flag. Over MCP, `repo` names the repository and target
paths are relative to its root ([MCP](mcp.md)). Never reinterpret a refused or unsupported
target as a working-tree diff.

## Working-tree diff

`gloves-off review` compares the working tree with HEAD: staged, unstaged and non-ignored
untracked changes together. The target words `diff`, `changes` and `staged` all select that
whole diff; `staged` does not narrow it to the index. With no eligible change the review
refuses ("no changes to review"); excluded files may still differ. `--kind diff PATH`
refuses: use `--focus` to direct attention, or `--kind code` for existing source.

## Existing code

`gloves-off review PATH --kind code` reviews the current repository with attention on PATH;
`gloves-off review --kind code` reviews it without one, and works on a clean checkout. PATH is
relative to your working directory and must exist inside the repository. It becomes a focus
line ("Review existing code at PATH. Trace its relevant callers and tests."); the reviewer
can still read every eligible file. A directory is detected as code without `--kind`. A
`.md`, `.markdown`, `.rst` or `.txt` file refuses until you pass `--kind plan` or
`--kind code`.

## Plans

For one proposal, `gloves-off review PATH --plan-only` limits source to that exact
file. References and prior versions are excluded. The manifest, follow-ups
and freshness check retain that boundary. Hard links are refused too.

`gloves-off review PATH --kind plan` supplies the complete plan with its path and SHA-256, and
the rest of the repository through the reviewer's tools. References in the plan are not
fetched; supporting files are available, not assumed read. The plan must be a non-empty,
non-ignored regular file inside the repository, not a symlink or under one, and not
credential-shaped, binary or oversized; anything else refuses before any reviewer check. A
plan whose context exceeds the request cap refuses: do not silently trim it to fit. A plan
candidate must show what implementing a named step would break or which requirement it
fails; an existing defect matters only when the plan depends on or worsens it.

## Conversation

For “Gloves off on what you just said”, keep the relevant answer intact, including
its assumptions and tradeoffs. Supply the user's constraints separately.
Use `--from-chat` with the excerpt on stdin, or MCP `chat_text` on preview.
Use `--with-code` (MCP `with_code=true`) when the answer is about the project. Without it
the reviewer sees only the excerpt and cannot check a claim against the code. This includes eligible supporting files and uncommitted changes.
Never add code to an explicit excerpt-only request.

This path uses Plans and code delegation for a matching folder, with or without Git.
When the preview returns no `chat_request`, use the exact preview ID for
one local approval. Repeat the same excerpt and brief after confirmation. The
virtual `glovesoff-chat.md` lives in the capture only. Verify the run against
the retained excerpt. Check later corrections separately. If direct text
review is unavailable, explain what is missing. Do not switch to a diff
or leave a file in the project unless the user wants a saved plan.

## Commits and ranges

- `REF --kind commit` compares a commit with its sole parent; a root commit compares with an
  empty tree. A merge commit refuses: name the range you mean, such as `PARENT..MERGE`.
- `LEFT..RIGHT --kind range` compares the two endpoint trees. `LEFT...RIGHT` compares their
  merge base with RIGHT, and refuses when there is not exactly one merge base. These are tree
  comparisons, not per-commit audits.
- An explicit `--kind commit` or `--kind range` reads the target as a revision even when a
  file has the same name.
- Only local history is read. A shallow repository or a missing object refuses; Gloves Off does
  not fetch or change the checkout for these targets.
- Paths that would collide on this filesystem, by case or Unicode form, refuse.
- `verify` re-resolves the expression you gave: a moved branch reads STALE, while a fixed SHA
  stays CURRENT across unrelated checkout edits. CURRENT says the selected revisions match,
  not that a finding applies to today's checkout; check that separately.

## GitHub pull requests

`gloves-off review https://github.com/OWNER/REPO/pull/N` reviews the PR head against GitHub's
merge base; the URL is detected without `--kind pr`. Only full github.com URLs work: bare
numbers, `#N`, other short references, Enterprise hosts and other forges refuse. The
operator's installed `gh` login supplies identity and exact SHAs, and the objects are fetched
into private temporary storage without changing the checkout. Run it from inside a git
checkout, which supplies configuration and the artifact context but not the source. The PR
title, description and comments are not part of the target.

`verify`, `recruit` and `resolve-recruitment` re-check GitHub: a moved PR reads STALE, and
unavailable GitHub, `gh` or authentication reads UNKNOWN. The PR's source identity does not
establish that a finding applies to your local checkout.

## Other refusals

- Secret-shaped content in the initial context refuses; later tool results redact detected
  values and report the redaction.
- A report with schema-1 provenance always verifies UNKNOWN. Keep it as historical evidence
  and run fresh discovery.
