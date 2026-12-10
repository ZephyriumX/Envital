# Deployment (free tiers)

## API → Render (free web service, Docker)
1. Push the repo to GitHub (see `PUSH_GUIDE.md`).
2. Render dashboard → **New → Blueprint** → select the repo. `render.yaml` defines the service; migrations run on start.
3. Optional persistence: create a free Postgres (e.g. Neon), copy its connection string, set it as `DATABASE_URL` on the Render service. Without it SQLite is used and **data is lost on restart/sleep** (fine for a demo).
4. Open `https://<service>.onrender.com/docs`. Free instances sleep after inactivity (first request is slow). Seed demo data: `curl -X POST '<url>/demo/seed?users=4&days=14&seed=7'` (enabled by `ENABLE_DEMO_SEED=true`; set false for a real deployment).

## Dashboard → Streamlit Community Cloud
1. share.streamlit.io → New app → your repo, branch `main`, main file `dashboard/app.py`, Python 3.13 (Advanced settings).
2. It installs `dashboard/requirements.txt` and by default reads the committed snapshot in `data/demo` — no backend needed.
3. To show live API data instead, add secret/env `ENVITAL_API_URL=https://<service>.onrender.com` and pick the API source in the sidebar.

## Local / self-hosted
`docker compose up --build` → API :8000, dashboard :8501, Postgres.

Note: Docker image build itself was not executed in the build sandbox (entrypoint and Postgres migration path were tested directly); if the first Render build fails, check its log and report the error.
