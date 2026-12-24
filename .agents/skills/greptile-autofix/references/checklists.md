# Greptile autofix checklists

## Each round

- [ ] `status` shows `fresh: true` and `review_running: false` before reading findings
- [ ] Read inline threads **and** `status --full` summary Findings
- [ ] Each finding classified: fixed or declined, with a reason
- [ ] Searched for the same pattern beyond the flagged line
- [ ] Targeted checks per the repo's agent instructions passed; failures caused by the fix are fixed
- [ ] Commit has only fix files, repo-style message, no attribution
- [ ] Pushed without force; recorded the new short SHA
- [ ] Every Greptile thread replied to and resolved; `unresolved` is `[]`
- [ ] Re-review requested with the new head SHA (round < 3 and score < 5)

## Finish

- [ ] Stopped at 5/5 fresh, or reported round cap / timeout
- [ ] Leftover threads after 5/5 replied to and resolved, code unchanged
- [ ] Local HEAD equals PR head; working tree has no stray changes
- [ ] Report table, checks run/skipped, unrelated CI failures, PR link
