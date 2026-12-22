from django import forms

from catalog.insurers import ISAPRES
from catalog.models import Coverage
from labs.geo import distance_km, geocode, visit_fee

from .models import Order
from .rut import format_rut

ALLOWED_TYPES = {
    "image/jpeg", "image/png", "image/webp", "image/heic", "image/heif", "application/pdf",
}
MAX_BYTES = 10 * 1024 * 1024


class OrderUploadForm(forms.Form):
    file = forms.FileField(label="Foto o PDF de tu orden médica")

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.content_type not in ALLOWED_TYPES:
            raise forms.ValidationError("Sube una foto (JPG, PNG, HEIC) o un PDF.")
        if upload.size > MAX_BYTES:
            raise forms.ValidationError("El archivo es muy grande. El máximo es 10 MB.")
        return upload


class OrderDetailsForm(forms.ModelForm):
    class Meta:
        model = Order
        fields = ["coverage", "isapre", "address", "address_place_id", "latitude", "longitude", "apartment",
                  "address_notes"]
        labels = {
            "coverage": "¿Cuál es tu sistema previsional de salud?",
            "isapre": "¿Cuál es tu isapre?",
            "address": "¿Dónde te tomamos la muestra?",
            "apartment": "Depto, casa u oficina",
            "address_notes": "Indicaciones para llegar",
        }
        widgets = {
            "coverage": forms.RadioSelect,
            "isapre": forms.Select(choices=[("", "Elige tu isapre")] + [(name, name) for name in ISAPRES]),
            "address_place_id": forms.HiddenInput,
            "latitude": forms.HiddenInput,
            "longitude": forms.HiddenInput,
            "address": forms.TextInput(attrs={"placeholder": "Calle, número y comuna", "autocomplete": "street-address"}),
            "apartment": forms.TextInput(attrs={"placeholder": "Ej: depto 504, torre B"}),
            "address_notes": forms.TextInput(attrs={"placeholder": "Ej: tocar el timbre 504, conserje"}),
        }

    def __init__(self, *args, lab, require_all=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.update(phone_fields())
        self.fields["contact_phone"].label = "Tu teléfono"
        self.fields["contact_phone"].required = require_all
        if self.instance.pk and self.instance.is_service_booking:
            self.fields["patient_name"] = patient_name_field(lab.vocab)
            self.fields["patient_name"].required = require_all
            self.initial["patient_name"] = self.instance.patient_name
        if self.instance and self.instance.contact_phone and not self.is_bound:
            self.initial["phone_country"], self.initial["contact_phone"] = split_phone(self.instance.contact_phone)
        self.lab = lab
        self.fields["coverage"].queryset = Coverage.objects.filter(lab=lab, active=True)
        self.fields["coverage"].empty_label = None
        self.fields["coverage"].label = lab.vocab.coverage_question
        self.fields["coverage"].label_from_instance = lambda c: f"{c.name} · {c.hint}" if c.hint else c.name
        self.fields["address"].label = lab.vocab.address_question
        self.isapre_ids = [str(c.pk) for c in self.fields["coverage"].queryset if c.kind == "isapre"]
        self.require_all = require_all
        self.fields["coverage"].required = require_all and lab.single_coverage is None
        self.fields["address"].required = require_all and lab.home_visits

    def clean(self):
        data = super().clean()
        raw = data.get("contact_phone")
        if raw:
            phone = normalize_phone(data.get("phone_country"), raw)
            if phone:
                data["contact_phone"] = phone
            elif self.require_all:
                self.add_error("contact_phone", "Revisa el teléfono.")
            else:
                data["contact_phone"] = ""
        if self.lab.single_coverage is not None:
            data["coverage"] = self.lab.single_coverage
        coverage = data.get("coverage")
        if coverage is None or coverage.kind != "isapre":
            data["isapre"] = ""
        elif self.require_all and not data.get("isapre"):
            self.add_error("isapre", "Elige tu isapre.")
        lat, lng = data.get("latitude"), data.get("longitude")
        if lat is None or lng is None:
            data["latitude"] = data["longitude"] = None
        lab = self.lab
        self.distance_km = None
        if not lab.home_visits:
            # patients come to the center: no address, no visit fee
            for name in ("address", "address_place_id", "apartment", "address_notes"):
                data[name] = ""
            data["latitude"] = data["longitude"] = None
            self.visit_fee_clp = 0
            return data
        if self.require_all and data.get("address") and data["latitude"] is None:
            self._locate_typed_address(data)
        if data["latitude"] is not None and lab.latitude is not None:
            self.distance_km = round(distance_km(lab.latitude, lab.longitude, data["latitude"], data["longitude"]), 1)
        self.visit_fee_clp = visit_fee(lab, self.distance_km) if data.get("address") else None
        if data.get("address") and self.visit_fee_clp is None and self.fields["address"].required:
            self.add_error("address", f"Por ahora no llegamos a esa dirección: está a más de {lab.max_visit_km:g} km.")
        return data

    def clean_patient_name(self):
        name = " ".join(self.cleaned_data["patient_name"].split())
        if len(name) < 3:
            if self.require_all:
                raise forms.ValidationError("Escribe el nombre completo.")
            return ""
        return name

    def _locate_typed_address(self, data):
        """Pins an address written by hand. When Google can't pin it, the booking goes on without a location."""
        place = geocode(data["address"], self.lab)
        if place is None:
            return
        in_range = self.lab.latitude is None or visit_fee(self.lab, distance_km(
            self.lab.latitude, self.lab.longitude, place.latitude, place.longitude)) is not None
        if in_range or place.is_precise:
            data["latitude"], data["longitude"] = place.latitude, place.longitude
            data["address_place_id"] = place.place_id

    def save(self, commit=True):
        order = super().save(commit=False)
        if self.cleaned_data.get("contact_phone"):
            order.contact_phone = self.cleaned_data["contact_phone"]
        if "patient_name" in self.cleaned_data:
            order.patient_name = self.cleaned_data["patient_name"]
        order.distance_km = self.distance_km
        order.visit_fee_clp = self.visit_fee_clp
        if commit:
            order.save()
        return order


# Country calling codes offered next to the phone field; Chile first and preselected.
PHONE_COUNTRIES = [
    ("56", "🇨🇱 +56 9"), ("54", "🇦🇷 +54"), ("591", "🇧🇴 +591"), ("55", "🇧🇷 +55"), ("57", "🇨🇴 +57"),
    ("593", "🇪🇨 +593"), ("34", "🇪🇸 +34"), ("1", "🇺🇸 +1"), ("52", "🇲🇽 +52"), ("595", "🇵🇾 +595"),
    ("51", "🇵🇪 +51"), ("598", "🇺🇾 +598"), ("58", "🇻🇪 +58"),
]


def split_phone(phone):
    """'+56912345678' -> ('56', '12345678'): what the two booking fields show for a saved number."""
    digits = "".join(ch for ch in phone or "" if ch.isdigit())
    if not phone or not phone.startswith("+"):
        return "56", digits
    for code, _ in sorted(PHONE_COUNTRIES, key=lambda c: -len(c[0])):
        if digits.startswith(code):
            national = digits[len(code):]
            if code == "56" and len(national) == 9 and national.startswith("9"):
                national = national[1:]
            return code, national
    return "56", "+" + digits


def normalize_phone(code, raw):
    """The number in international form ('+56912345678'), or '' when it doesn't look like a phone."""
    code = code or "56"
    digits = "".join(ch for ch in raw or "" if ch.isdigit())
    if (raw or "").strip().startswith("+"):
        phone = "+" + digits
    elif code == "56":
        digits = digits.lstrip("0")
        if len(digits) == 11 and digits.startswith("56"):
            digits = digits[2:]
        if len(digits) == 8:
            digits = "9" + digits  # the field already shows +56 9
        phone = "+56" + digits if len(digits) == 9 else ""
    else:
        digits = digits.lstrip("0")
        phone = "+" + code + digits if len(digits) >= 6 else ""
    return phone if len(phone.lstrip("+")) >= 8 else ""


def phone_fields():
    return {
        "phone_country": forms.ChoiceField(
            choices=PHONE_COUNTRIES, initial="56", required=False,
            widget=forms.Select(attrs={"aria-label": "Código de país", "data-phone-country": ""})),
        "contact_phone": forms.CharField(
            label="Tu teléfono", max_length=30,
            error_messages={"required": "Déjanos un teléfono para confirmar la visita."},
            widget=forms.TextInput(attrs={"type": "tel", "inputmode": "tel", "autocomplete": "tel-national",
                                          "placeholder": "1234 5678", "data-phone-number": ""})),
    }


def patient_name_field(words):
    return forms.CharField(
        label=words.name_label if words else "Nombre completo del paciente", max_length=160,
        error_messages={"required": "Escribe el nombre."},
        widget=forms.TextInput(attrs={"autocomplete": "name", "placeholder": "Nombre y apellidos"}))


class BookingForm(forms.Form):
    """Step 4. The phone is asked in step 2; only orders that arrive here without one ask for it again."""
    slot = forms.CharField(error_messages={"required": "Elige una hora."})

    def __init__(self, *args, ask_phone=False, ask_patient=False, ask_name=True, lab=None, **kwargs):
        super().__init__(*args, **kwargs)
        words = lab.vocab if lab else None
        self.ask_phone = ask_phone
        self.ask_patient = ask_patient
        if ask_phone:
            self.fields.update(phone_fields())
        if ask_patient:
            # Asked only when the order didn't give us a name and a valid RUT (or there was no order).
            ask_rut = words.ask_rut if words else True
            if ask_name:
                self.fields["patient_name"] = patient_name_field(words)
            if ask_rut:
                self.fields["patient_rut"] = forms.CharField(
                    label=words.rut_label if words else "RUT del paciente", max_length=20,
                    error_messages={"required": "Escribe el RUT."},
                    widget=forms.TextInput(attrs={"placeholder": "12.345.678-5", "autocapitalize": "characters",
                                                  "data-rut": ""}))

    def clean_patient_rut(self):
        rut = format_rut(self.cleaned_data["patient_rut"])
        if not rut:
            raise forms.ValidationError("Revisa el RUT: el dígito verificador no calza.")
        return rut

    def clean_patient_name(self):
        name = " ".join(self.cleaned_data["patient_name"].split())
        if len(name) < 3:
            raise forms.ValidationError("Escribe el nombre completo.")
        return name

    def clean(self):
        cleaned = super().clean()
        if self.ask_phone and cleaned.get("contact_phone") is not None:
            phone = normalize_phone(cleaned.get("phone_country"), cleaned["contact_phone"])
            if phone:
                cleaned["contact_phone"] = phone
            else:
                self.add_error("contact_phone", "Revisa el teléfono.")
        return cleaned
