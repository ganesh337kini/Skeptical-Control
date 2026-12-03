# Phase 5 Research Reproducibility

## Current evidence status

The repository contains Phase 4 implementation and reported scientific results. A fresh database created during Phase 5 initially had no `research_experiments` or `research_batches` rows. The schema now exists, but the claimed 585 historical rows were not imported or independently verified.

Do not present the historical report as a newly reproduced result.

## Verified scientific code

- Phase 4 approach variants
- RCA corruption
- Ablation variants
- Robustness matrices
- Statistical analysis
- JSON/CSV export routes
- PostgreSQL persistence models

## Reproduction commands

```powershell
docker compose up --build
cd research-engine
python -m pytest
cd ../backend
npm test -- --runInBand
cd ../frontend
npm test -- --run
```

Before a new scientific release, record:

- Git commit
- Docker and Python versions
- Random seeds
- Batch ID
- Trial count
- Dataset/environment version
- Raw and aggregate metric definitions
- Statistical corrections
