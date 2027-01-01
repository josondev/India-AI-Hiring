# Runtime Validation Report

**Generated**: 2027-01-01T13:36:10+05:30
**Target**: Dellivery NDR Rescue demo and Ops frontend

## Summary

| Step | Status | Exit code | Details |
|---|---|---:|---|
| Python tests | PASS | 0 | 67 tests passed, including demo isolation and simulated write-back |
| Browser E2E | PASS | 0 | 3 Chromium journeys passed against a live Uvicorn server |
| Reflex frontend | PASS | 0 | Production frontend export completed with Node 22.24.0 |
| Bicep templates | PASS | 0 | `infra/main.bicep` and `infra/app.bicep` built with Azure CLI |
| Container images | UNVERIFIED | n/a | Docker CLI/daemon unavailable in this environment; CI includes both image builds |

**Overall**: NEEDS_SIGNOFF — application, browser, frontend, and IaC validation passed; container builds and Azure deployment were not run locally.

## Environment and test evidence

- Node.js: 20.19.6 installed; Playwright Chromium installed successfully.
- Reflex production compilation used temporary Node.js 22.24.0 because the frontend requires Node 22+.
- Docker: unavailable (`Get-Command docker` returned no executable).
- Infrastructure tier: embedded/in-memory SQLite and fake TMS for isolated demo tests. No real TMS, Azure SQL, or containerized service was contacted.
- Browser tier: Playwright/Chromium, primary path; no browser-tier fallback.
- Startup: PASS — Playwright started Uvicorn at `http://127.0.0.1:8010`; the `/demo` readiness URL responded.
- Python: `python -m unittest discover -s tests -v` — exit code 0, 67 passed.
- Browser: `npm run test:e2e` — exit code 0, 3 passed:
  - Public sample conversation and customer-chat preview.
  - Refusal confirmation and simulated completion.
  - Customer text rendered as text and unknown demo ID rejected.
- Frontend: `python -m reflex export --frontend-only --env prod --no-zip` from `ops_frontend` — exit code 0 with `DELLIVERY_API_URL` configured.
- IaC: `az bicep build` succeeded for both deployment templates.
- Dependency setup: `npm ci` — exit code 0; `npm audit --omit=dev` reported no vulnerabilities.

## Gaps

- Docker image builds were not executed locally because Docker is unavailable; CI is configured to build the API and frontend images.
- Azure deployment and live TMS behavior were not exercised.
- Demo data is process-local and resets when the API process restarts or scales to zero.
