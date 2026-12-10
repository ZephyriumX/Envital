# Pushing to GitHub (ZephyriumX/Envital)

The original repo contains tracked junk (e.g. `pgdata/`, `envital.db`); deleting it removes it from the tree but **not from git history**. If any of it is sensitive, rewrite history or create a fresh repo.

```bash
git clone https://github.com/ZephyriumX/Envital.git envital-new && cd envital-new
git checkout -b rebuild-v1
git rm -r -q --cached . && find . -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +
unzip -q ../Envital-complete.zip -d /tmp/envital && cp -a /tmp/envital/Envital/. .   # adjust path to the unzipped folder
python -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt && pytest -q   # sanity check
git add -A && git status    # confirm no .db / .env / pgdata
git commit -m "Rebuild Envital+: core pipeline, API, dashboard, evaluation, deployment"
git push -u origin rebuild-v1
```
Open a pull request into `main` (CI in `.github/workflows/ci.yml` runs the tests), merge, then follow `DEPLOY.md`. Optional: split into several commits (core / backend / dashboard / docs) for a readable history.
