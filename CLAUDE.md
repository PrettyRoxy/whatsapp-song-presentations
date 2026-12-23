# Working in this repository

- Never commit or push directly to `main`. Start each change on a new branch from
  an up-to-date `main`, named after the change (for example `fix-slide-warning`).
- Before pushing, run `ruff check .`, `python -m unittest discover` and `npm test`.
- Push the branch and open a pull request. Merge only when the owner says so.
- Deploy to the server from an up-to-date `main` after the merge, so the live
  script matches `main`. `deploy/deploy.sh` sends the files in the current
  checkout, so check which branch is checked out first.
