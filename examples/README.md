# Przykłady danych wejściowych (`examples/`)

## 1. Brudny zestaw Excela (`dirty_boreholes.xlsx`) — test 12 reguł QA i naprawy

```powershell
geobridge import-xlsx examples/dirty_boreholes.xlsx --db demo.sqlite --project-id demo-dirty
geobridge audit demo-dirty --db demo.sqlite --report-md demo_raport.md
geobridge propose-axis-swap demo-dirty --db demo.sqlite
geobridge propose-unit-fix demo-dirty --db demo.sqlite
geobridge propose-eoh-sync demo-dirty --db demo.sqlite
geobridge changesets demo-dirty --db demo.sqlite
```

Próba eksportu przed naprawą zostanie zablokowana przez bramkę QA:

```powershell
geobridge export-gpkg demo-dirty demo.gpkg --db demo.sqlite
```

## 2. Czysty zestaw CSV (`clean_csv/`) — eksport do AGS4, GPKG, GeoJSON, DXF i kart HTML/SVG

```powershell
geobridge import-csv examples/clean_csv --db demo.sqlite --project-id demo-clean --strict
geobridge export-ags4 demo-clean out.ags --db demo.sqlite
geobridge export-gpkg demo-clean out.gpkg --db demo.sqlite
geobridge export-geojson demo-clean out.geojson --db demo.sqlite
geobridge export-dxf demo-clean out.dxf --db demo.sqlite
geobridge export-cards demo-clean karty_otworow.html --db demo.sqlite
```
