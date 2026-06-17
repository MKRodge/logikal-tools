# logikal-tools

Python parsers for [Orgadata Logikal](https://www.orgadata.com/) file formats.

Logikal is widely used across Europe for aluminium fenestration design. This library
extracts structured data from the files Logikal exports — OPT PDF reports, Material
Analysis cost sheets, proforma invoices, and cut optimisation PDFs — so you can build
integrations, pricing tools, or production workflows on top of them.

## Install

```bash
pip install logikal-tools
```

Optional — bifold slave-configuration detection (requires OpenCV):

```bash
pip install "logikal-tools[slave-detection]"
```

## Parsers

### OPT Report (Position Drawing + Quotation PDF)

```python
from logikal_tools import parse_opt_report

report = parse_opt_report("Order123.pdf")
print(report.project_name, report.quotation_number)
for pos in report.positions:
    print(pos.position_id, pos.model, pos.quantity, pos.unit_price)
```

### Material Analysis (Excel or PDF export)

```python
from logikal_tools import extract_ma, effective_cost, profile_waste

rec = extract_ma("MA_Job456.xlsx")
print(rec["grand"])                 # (required £, total £)
cost = effective_cost(rec)          # float — required cost to use for pricing
waste, pct = profile_waste(rec)     # profile offcut exposure
```

### Cut Optimisation PDF

```python
from logikal_tools import parse_cut_opt_pdf, match_positions_to_db

result = parse_cut_opt_pdf("CutOpt.pdf")
# {'included_positions': {'ALUMINIUM': ['P01', 'P02']}, 'raw_text': ...}

# Match extracted names to your DB records (duck-typed: any objects with .name):
matches = match_positions_to_db(result["included_positions"], db_positions)
```

### Proforma Invoice

```python
from logikal_tools.proforma import ProformaExtractor

extractor = ProformaExtractor()          # text-pattern extraction only
# extractor = ProformaExtractor(rules_path="/path/to/rules.yaml")  # + YAML rules

data = extractor.extract_all(proforma_text_dict)
```

### Slave Detector (optional, requires OpenCV)

```python
from logikal_tools.proforma import SlaveDetector

detector = SlaveDetector()
with open("panel_image.png", "rb") as f:
    has_slave = detector.detect_slave(f.read())
```

## Licence

Apache 2.0 — see [LICENSE](LICENSE).

## Contributing

Issues and pull requests welcome at
[github.com/markrodgersux/logikal-tools](https://github.com/markrodgersux/logikal-tools).
