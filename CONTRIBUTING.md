# Contributing to geobridge-qa

Dziękujemy za chęć rozwoju `geobridge-qa`!

## Środowisko deweloperskie

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev,gis]"
```

## Wymagania jakościowe przed PR

1. Wszystkie testy muszą przechodzić:
   ```powershell
   pytest -v
   ```
2. Kod w `src/geobridge` musi przechodzić ścisłe typowanie:
   ```powershell
   mypy
   ```
3. Brak komentarzy `# TODO` oraz brak cichego połykania błędów (wszelkie anomalie danych wejściowych trafiają do `AuditFinding`).
4. Reguły QA w `src/geobridge/qa/rules.py` nigdy nie modyfikują danych automatycznie — zmiany przechodzą wyłącznie przez `ChangeSet` i `AuditLogEntry`.
