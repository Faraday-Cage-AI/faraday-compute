# References

- Greptile triggers: https://www.greptile.com/docs/code-review/developer-essentials
  (`@greptileai` triggers a review; drafts are skipped; reviews take 1–5 minutes)
- Greptile review filters and auto-review: https://www.greptile.com/docs/code-review-bot/trigger-code-review
  ("By default, Greptile only reviews the initial PR.")
- Confidence score meaning: https://www.greptile.com/docs/code-review/first-pr-review
- Prior art, Greptile's own loop skill: https://github.com/greptileai/skills (`skills/greploop`)
- GitHub GraphQL mutations used: `addPullRequestReviewThreadReply`, `resolveReviewThread`
  (https://docs.github.com/en/graphql/reference/mutations)
- Greptile bot login: `greptile-apps` (GraphQL) / `greptile-apps[bot]` (REST)

## Observed examples (Faraday-Cage-AI/platform)

- #423: re-review via `@greptileai review` comment produced `Reviews (2)`, 5/5,
  plus one new P2 thread; threads replied `Fixed in <sha>: …` and resolved.
- #427: fixes pushed and threads resolved, but no re-review requested; still 2/5
  on an older SHA.
- #430: 4/5, one P1 thread; the fix revealed six more failures in the same test file.
