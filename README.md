# SmartPalletizer

SmartPalletizer is a warehouse pallet optimization demo built with Vue 3, Element Plus, FastAPI, SQLAlchemy, SQLite, and Docker Compose.

## Features

- Excel template download and strict import validation with `openpyxl`
- Offline global optimization with asynchronous task polling
- Mathematical programming solver based on `PuLP + CBC`
- Heuristic solver retained for benchmark comparison
- Online quick merge suggestions for identical pallets
- Tray lock/unlock management with dual tray status fields
- Capacity calibration and simple self-learning adjustment
- Dashboard pages for warehouse operators

## Project Structure

```text
SmartPalletizer/
  backend/
  frontend/
  docker-compose.yml
  .env.example
  README.md
```

## Local Run

### Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

### Frontend

```powershell
cd frontend
npm install
npm run dev
```

The frontend dev server runs on `http://localhost:5173` and proxies `/api` to the backend.

## Docker Compose

```powershell
docker compose up --build
```

After startup:

- Frontend: `http://localhost:8080`
- Backend OpenAPI: `http://localhost:8000/docs`

## Full Startup Guide

### Option A: Local Development

1. Start the backend:

```powershell
cd D:\AGENT\SmartPalletizer\backend
py -3 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

2. Start the frontend in another terminal:

```powershell
cd D:\AGENT\SmartPalletizer\frontend
npm install
npm run dev
```

3. Open:

- Frontend: `http://localhost:5173`
- Backend docs: `http://localhost:8000/docs`

### Option B: Docker One-Click Startup

```powershell
cd D:\AGENT\SmartPalletizer
docker compose up --build
```

Open:

- Frontend: `http://localhost:8080`
- Backend docs: `http://localhost:8000/docs`

### Recommended Validation Flow After Startup

1. Download the Excel template from `GET /api/import/template`
2. Fill and upload the workbook through the Import page or `POST /api/import/excel`
3. Run default offline optimization (MIP)
4. Run heuristic-only optimization for comparison
5. Run benchmark and stability analysis

## Example Workflow

1. Open the import page and download the Excel template.
2. Fill the `Materials`, `Orders`, `CurrentInventory`, and `Inbounds` sheets.
3. Upload the workbook and confirm that validation passes.
4. Review tray and order summaries on the overview page.
5. Start offline optimization and wait for the polling result.
6. Compare per-order pallet counts before and after optimization.
7. Open online merge suggestions and execute selected merges.
8. Use the calibration page to adjust `unit_volume` from real tray loading feedback.

## Solver Modes

- `POST /api/offline-optimizations/run` defaults to the mathematical programming solver (`solver=mip`)
- `POST /api/offline-optimizations/run?solver=heuristic` runs the heuristic-only version
- `POST /api/offline-optimizations/benchmark` generates a heuristic-vs-MIP comparison summary and chart under `backend/app/artifacts/`
- `POST /api/offline-optimizations/stability-analysis` generates perturbation-based stability diagnostics for the current imported Excel dataset

### Optional Offline Optimization Payload

You can also pass a JSON body to tune the solver while keeping the current Excel import flow unchanged:

```json
{
  "solver": "mip",
  "transfer_penalty": 0.02,
  "solver_time_limit": 90,
  "candidate_tray_limit": 200,
  "order_weights": {
    "ORD-001": 3.0,
    "ORD-002": 1.5
  }
}
```

- `solver`: `mip` or `heuristic`
- `transfer_penalty`: corresponds to `lambda`
- `solver_time_limit`: CBC time limit in seconds
- `candidate_tray_limit`: pre-filter tray count for large-scale runs
- `order_weights`: corresponds to `w_o`

### MIP Artifact Export

When the MIP solver runs through `/api/offline-optimizations/run`, variable-level artifacts are exported under:

```text
backend/artifacts/<task_id>/
  solver_config.json
  q.csv
  alloc.csv
  trans.csv
  x.csv
  y.csv
  u.csv
```

These files help compare Excel input realism against the exact model by exposing the actual variable assignments.

### Stability Analysis Example

Send a request like this to stress-test whether the current Excel data is overly idealized or too fragile:

```json
{
  "candidate_tray_limit": 200,
  "solver_time_limit": 60,
  "transfer_penalty": 0.02,
  "demand_perturbation_pct": 0.05,
  "volume_perturbation_pct": 0.05,
  "inbound_perturbation_pct": 0.10,
  "include_mixed_scenario": true,
  "random_seed": 42
}
```

This endpoint writes:

- `backend/artifacts/stability_analysis.png`
- `backend/artifacts/stability_analysis.json`

The JSON report includes solver success rate, pallet-count ranges across scenarios, heuristic-vs-MIP gap metrics, and risk flags indicating potential Excel-data distortion.

## Excel Template Rules

### Materials

- `material_code`: unique, required
- `name`: required
- `unit_volume`: positive float, required
- `has_demand`: `0` or `1`

### Orders

- `order_code`: required
- `line_no`: positive integer, unique within an order
- `material_code`: must exist in `Materials`
- `qty`: positive float

### CurrentInventory

- `tray_code`: required
- `material_code`: must exist in `Materials`
- `qty`: positive float
- `location_status`: one of `ASRS`, `STAGING`, `LINE`
- `biz_status`: one of `AVAL`, `LOCKED`, `HOLD`
- `manual_locked`: `0` or `1`

### Inbounds

- `inbound_code`: unique, required
- `material_code`: must exist in `Materials`
- `qty`: positive float
- `arrival_batch`: required

## Notes

- Capacity usage is calculated as `sum(qty * unit_volume) <= 0.9`.
- Offline optimization simulates a long-running night batch by sleeping for 10 seconds.
- The MIP solver enforces tray capacity, inbound allocation, order fulfillment, and no-demand isolation constraints on the imported Excel data.
- SQLite data is persisted with Docker volumes.
