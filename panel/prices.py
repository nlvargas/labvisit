"""The lab's price list as a table: what the panel edits and what goes in and out of Excel."""
import io
from dataclasses import dataclass, field

from django.db import transaction

from catalog.models import Coverage, Exam, Price

NAME, CATEGORY, DESCRIPTION, DURATION, SYNONYMS, ACTIVE = (
    "Servicio", "Categoría", "Descripción", "Duración (min)", "Otros nombres", "Activo")
YES = {"si", "sí", "s", "yes", "y", "1", "x", "true", "verdadero"}
NO = {"no", "n", "0", "false", "falso"}


@dataclass
class ImportResult:
    created: int = 0
    updated: int = 0
    errors: list = field(default_factory=list)
    ignored_columns: list = field(default_factory=list)


def coverages(lab):
    return list(Coverage.objects.filter(lab=lab, active=True).order_by("position", "id"))


def rows(lab):
    """Services with their prices in coverage order, categories first, then by name."""
    covs = coverages(lab)
    prices = {(p.exam_id, p.coverage_id): p.amount_clp for p in Price.objects.filter(exam__lab=lab)}
    services = Exam.objects.filter(lab=lab).order_by("-active", "category", "name")
    return covs, [(exam, [(c, prices.get((exam.pk, c.pk))) for c in covs]) for exam in services]


def price_header(coverage):
    return f"Precio {coverage.name}"


def export_workbook(lab):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    covs, table = rows(lab)
    book = Workbook()
    sheet = book.active
    sheet.title = "Precios"
    header = [NAME, CATEGORY, DESCRIPTION, DURATION] + [price_header(c) for c in covs] + [SYNONYMS, ACTIVE]
    sheet.append(header)
    for exam, cells in table:
        sheet.append([exam.name, exam.category, exam.description, exam.duration_min] + [a for _, a in cells]
                     + [", ".join(exam.synonym_list), "Sí" if exam.active else "No"])
    bold, fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F2937")
    for cell in sheet[1]:
        cell.font, cell.fill, cell.alignment = bold, fill, Alignment(vertical="center")
    widths = [42, 22, 40, 15] + [16] * len(covs) + [36, 9]
    for i, width in enumerate(widths, start=1):
        sheet.column_dimensions[sheet.cell(1, i).column_letter].width = width
    for col in range(5, 5 + len(covs)):
        for cell in sheet.iter_cols(min_col=col, max_col=col, min_row=2):
            for c in cell:
                c.number_format = '"$"#,##0'
    sheet.freeze_panes = "B2"
    yes_no = DataValidation(type="list", formula1='"Sí,No"', allow_blank=True)
    sheet.add_data_validation(yes_no)
    yes_no.add(f"{sheet.cell(1, len(header)).column_letter}2:{sheet.cell(1, len(header)).column_letter}2000")
    notes = book.create_sheet("Instrucciones")
    for line in [
        "Cómo actualizar tus precios",
        "",
        "1. Cambia los precios, duraciones o nombres en la hoja Precios.",
        "2. Para agregar un servicio, escríbelo en una fila nueva.",
        "3. Para dejar de ofrecer uno, pon No en la columna Activo. Los servicios que no estén en el archivo no cambian.",
        "4. Deja un precio vacío si ese servicio no se ofrece con esa tarifa.",
        "5. Sube el archivo en el panel, en Precios > Subir Excel.",
        "",
        "Los servicios se reconocen por su nombre: si cambias el nombre, se crea uno nuevo.",
    ]:
        notes.append([line])
    notes["A1"].font = Font(bold=True, size=13)
    notes.column_dimensions["A"].width = 110
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _number(value, label, row):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, (int, float)):
        number = value
    else:
        text = str(value).strip().replace("$", "").replace(" ", "").replace(".", "").replace(",", ".")
        try:
            number = float(text)
        except ValueError:
            raise ValueError(f"Fila {row}: {label} '{value}' no es un número.")
    if number < 0:
        raise ValueError(f"Fila {row}: {label} no puede ser negativo.")
    return round(number)


def _active(value, row):
    if value is None or str(value).strip() == "":
        return True
    text = str(value).strip().lower()
    if text in YES:
        return True
    if text in NO:
        return False
    raise ValueError(f"Fila {row}: en Activo escribe Sí o No (dice '{value}').")


def import_workbook(lab, data):
    """Creates or updates services by name. Rows with mistakes are skipped and reported; the rest apply."""
    from openpyxl import load_workbook

    result = ImportResult()
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        result.errors.append("No pudimos leer el archivo. Súbelo como Excel (.xlsx).")
        return result
    sheet = book["Precios"] if "Precios" in book.sheetnames else book.worksheets[0]
    table = list(sheet.iter_rows(values_only=True))
    if not table:
        result.errors.append("El archivo está vacío.")
        return result
    header = [str(h).strip() if h is not None else "" for h in table[0]]
    if NAME not in header:
        result.errors.append(f"Falta la columna {NAME}. Descarga el Excel del panel y úsalo como base.")
        return result
    col = {name: i for i, name in enumerate(header) if name}
    by_header = {price_header(c).lower(): c for c in coverages(lab)}
    price_cols = {i: by_header[h.lower()] for i, h in enumerate(header) if h.lower() in by_header}
    known = {NAME, CATEGORY, DESCRIPTION, DURATION, SYNONYMS, ACTIVE}
    result.ignored_columns = [h for i, h in enumerate(header) if h and h not in known and i not in price_cols]
    existing = {e.name.strip().lower(): e for e in Exam.objects.filter(lab=lab)}

    def cell(values, name):
        i = col.get(name)
        return values[i] if i is not None and i < len(values) else None

    with transaction.atomic():
        for number, values in enumerate(table[1:], start=2):
            name = str(cell(values, NAME) or "").strip()
            if not name:
                continue
            try:
                duration = _number(cell(values, DURATION), "la duración", number)
                amounts = {cov: _number(values[i] if i < len(values) else None, f"el precio {cov.name}", number)
                           for i, cov in price_cols.items()}
                active = _active(cell(values, ACTIVE), number) if ACTIVE in col else None
            except ValueError as error:
                result.errors.append(str(error))
                continue
            exam = existing.get(name.lower())
            if exam is None:
                exam = Exam(lab=lab, name=name[:160], sample_type=Exam.SampleType.OTHER)
                result.created += 1
            else:
                result.updated += 1
            if CATEGORY in col:
                exam.category = str(cell(values, CATEGORY) or "").strip()[:80]
            if DESCRIPTION in col:
                exam.description = str(cell(values, DESCRIPTION) or "").strip()[:240]
            if DURATION in col:
                exam.duration_min = duration
            if SYNONYMS in col:
                exam.synonyms = "\n".join(s.strip() for s in str(cell(values, SYNONYMS) or "").split(",") if s.strip())
            if active is not None:
                exam.active = active
            exam.save()
            existing[name.lower()] = exam
            for cov, amount in amounts.items():
                if amount is None:
                    Price.objects.filter(exam=exam, coverage=cov).delete()
                else:
                    Price.objects.update_or_create(exam=exam, coverage=cov, defaults={"amount_clp": amount})
    return result
