# `tests-node` — behaviour pins for the auth front door

The repo's own suite is `bun test tests`. These run under plain Node
(`npm run test:node`), because `bun` is not installed on the machine this was
written on, and a pin you cannot make fail is not a pin. `load-tsx.mjs`
transpiles the real `.ts`/`.tsx` sources and renders the real components, so
no row greps source text for a string.

## What was verified for #83, #84, #85, #87

25 rows green. Then eleven faults were planted one at a time, the suite run,
and the file reverted — baseline 25 pass / 0 fail before and after each.

| planted fault | rows red |
|---|---|
| `authErrors`: drop the string-`detail` branch | 1 |
| proxy: stop forwarding `Retry-After` | 1 |
| `verifyEmail`: claim a session always came back | 3 |
| `verify-email`: go to `/` whatever the API said | 3 |
| `verify-email`: show the old "you are signed in" wording | 1 |
| `SignInRefusalBar`: generic line for every refusal | 4 |
| `SignInRefusalBar`: ignore the sentence the API sent | 3 |
| `SignInRefusalBar`: drop `PASSWORD_SIGN_IN_DISABLED` from `WORDED` | 1 |
| `SignInRefusalBar`: swap its key for the generic one | 1 |
| `SignInRefusalBar`: remove its shield icon | 1 |
| `SignInRefusalBar`: give it the wrong-password red | 1 |
| CONTROL: reorder two keys in `locales/fr.json` | 0 — stayed green |

The sixth one is why the suite grew. The first pass left it alive: dropping the
worded-code exclusion made the bar render its worded line **and** the generic
one beside it, and every row only looked for its own key. Each worded row now
also counts the sentences on screen, which must be one.

Four came from the reviews of PR 90. Two: the refusal the page is named after
was falling through with the API's English sentence, one page after the
verify-email page said the same thing in 22 languages. Two more: its icon and
its colour were unpinned, and #83's Pain is that this refusal looked like a
wrong password — which is a red bar with a warning triangle.

## What could not be run here

`bun test tests` (no bun) and `tsc --noEmit` (the worktree has no
`node_modules`, and a symlinked tree has produced thousands of false errors
before). Types are unchecked.
