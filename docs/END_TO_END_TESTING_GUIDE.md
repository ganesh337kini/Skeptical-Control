# End-to-End Testing Guide

## Start

```powershell
docker compose up --build -d
```

Open:

- Frontend: http://localhost:5173
- Backend: http://localhost:3001
- Research engine: http://localhost:8000

## Core environment acceptance

1. Sign up or log in.
2. Upload `docs/examples/sample-microservices.zip`.
3. Open project details.
4. Click Start.
5. Confirm two containers are visible and `running`.
6. Open container logs.
7. Click Stop.
8. Confirm containers and persisted status reach `stopped`.
9. Repeat with an invalid ZIP and confirm `failed` plus a useful Compose error.

## Automated checks

```powershell
cd backend
npm run build
npm test -- --runInBand

cd ../frontend
npm run build
npm test -- --run

cd ../research-engine
python -m pytest
```

## Stop

```powershell
docker compose down
```

