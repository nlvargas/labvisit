import secrets
from datetime import datetime, time

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.urls import get_script_prefix, reverse
from django.utils import timezone
from django.utils.functional import cached_property

from .vocab import vocab

# First path segments that belong to the itinera.compile.cl site or to the app, so no business can use them.
RESERVED_SLUGS = {"app", "www", "email", "img", "index", "static", "media", "admin", "panel", "track", "whatsapp",
                  "order", "reservar", "api"}


FONTS = {
    "system": ("Sistema", ""),
    "montserrat": ("Montserrat", "Montserrat:wght@400;500;600;700"),
    "poppins": ("Poppins", "Poppins:wght@400;500;600;700"),
    "roboto": ("Roboto", "Roboto:wght@400;500;700"),
    "open-sans": ("Open Sans", "Open+Sans:wght@400;600;700"),
    "lato": ("Lato", "Lato:wght@400;700"),
    "nunito": ("Nunito", "Nunito:wght@400;600;700"),
    "raleway": ("Raleway", "Raleway:wght@400;500;600;700"),
    "outfit": ("Outfit", "Outfit:wght@400;500;600;700"),
    "jakarta": ("Plus Jakarta Sans", "Plus+Jakarta+Sans:wght@400;500;600;700"),
    "dm-sans": ("DM Sans", "DM+Sans:wght@400;500;600;700"),
    "mulish": ("Mulish", "Mulish:wght@400;600;700;800"),
}


class Lab(models.Model):
    class Corners(models.TextChoices):
        ROUNDED = "rounded", "Redondeadas"
        SQUARE = "square", "Rectas"

    class Business(models.TextChoices):
        LAB = "lab", "Laboratorio clínico"
        VET = "vet", "Veterinaria"
        PHYSIO = "physio", "Kinesiología"
        CARWASH = "carwash", "Lavado de autos"
        NURSING = "nursing", "Enfermería"
        HOMECARE = "homecare", "Salud a domicilio"
        PODIATRY = "podiatry", "Podología"

    name = models.CharField(max_length=120)
    slug = models.SlugField(unique=True, help_text="The lab's subdomain, for example 'biodata'.")
    phone = models.CharField(max_length=40, blank=True)
    whatsapp = models.CharField(max_length=40, blank=True)
    whatsapp_phone_number_id = models.CharField(
        max_length=40, blank=True, db_index=True, help_text="Phone number ID from the WhatsApp Cloud API."
    )
    is_active = models.BooleanField(default=True)
    business = models.CharField(max_length=10, choices=Business.choices, default=Business.LAB,
                                help_text="Sets the words the booking pages and the WhatsApp bot use.")
    home_visits = models.BooleanField(
        default=True, help_text="Visits at the patient's address, with routes and a visit fee. Off: patients "
                                "come to the center and no address is asked.")
    latitude = models.FloatField(null=True, blank=True, help_text="Where home visits start from.")
    longitude = models.FloatField(null=True, blank=True)
    visit_base_fee_clp = models.PositiveIntegerField(default=18000)
    visit_fee_per_km_clp = models.PositiveIntegerField(default=500)
    max_visit_km = models.FloatField(default=25, help_text="Addresses farther than this are out of the coverage area.")
    booking_days_ahead = models.PositiveSmallIntegerField(default=7)
    open_on_holidays = models.BooleanField(default=False, help_text="Offer hours on national public holidays.")
    slot_minutes = models.PositiveSmallIntegerField(
        default=60, help_text="Minutes between bookable start times when clients come to the center.")
    min_notice_hours = models.PositiveSmallIntegerField(default=2, help_text="Earliest a visit can be booked from now.")

    service_base_min = models.PositiveSmallIntegerField(default=10, help_text="Minutes per visit before counting tubes.")
    service_per_tube_min = models.PositiveSmallIntegerField(default=1, help_text="Minutes per distinct blood tube.")
    service_container_min = models.PositiveSmallIntegerField(
        default=5, help_text="Minutes added once when the visit includes a urine or stool sample.")
    travel_speed_kmh = models.FloatField(default=22, help_text="Average driving speed used to estimate travel times.")
    detour_factor = models.FloatField(default=1.4, help_text="Road distance divided by straight-line distance.")
    max_sample_age_min = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Longest a sample can wait before reaching the lab. Blank means no limit.")
    drop_off_min = models.PositiveSmallIntegerField(default=5, help_text="Minutes to leave samples at the lab.")
    lab_return_ratio = models.FloatField(
        default=0, help_text="Extra driving minutes accepted per minute the nurse waits at the lab instead of the car. "
                             "0 never adds optional returns.")
    min_lab_minutes = models.PositiveSmallIntegerField(
        default=30, help_text="Shortest wait at the lab that justifies an optional return.")
    discount_share = models.FloatField(
        default=1.0, help_text="Share of the route savings given back as a visit discount. 0 turns discounts off.")
    discount_max_clp = models.PositiveIntegerField(default=5000)
    discount_min_clp = models.PositiveIntegerField(default=1000, help_text="Smaller discounts are not shown.")

    brand_color = models.CharField(max_length=7, default="#1f6f5c", help_text="Main color, for example #5dc1cf.",
                                   validators=[RegexValidator(r"^#[0-9a-fA-F]{6}$", "Use a color like #5dc1cf.")])
    font = models.CharField(max_length=20, default="system", choices=[(k, v[0]) for k, v in FONTS.items()])
    corners = models.CharField(max_length=10, default=Corners.ROUNDED, choices=Corners.choices)
    logo = models.ImageField(upload_to="labs/logos/", blank=True, help_text="Shown instead of the name. PNG or SVG with transparent background.")
    logo_static = models.CharField(
        max_length=120, blank=True,
        help_text="A logo shipped with the app, under static/, for example 'labs/beatlab.png'. Used when there is no uploaded logo.")
    tagline = models.CharField(max_length=120, blank=True, help_text="Small line under the name, for example the legal name.")
    address_line = models.CharField(max_length=200, blank=True, help_text="Shown in the footer.")
    website_url = models.URLField(blank=True)
    show_landing = models.BooleanField(
        default=False, help_text="Home page with the business, its prices and a Reservar button, before booking.")
    headline = models.CharField(max_length=120, blank=True, help_text="Big line at the top of the business page.")
    about = models.TextField(blank=True, help_text="Business page: a short paragraph about the business.")
    highlights = models.TextField(blank=True, help_text="Business page: one selling point per line.")
    service_area = models.CharField(max_length=200, blank=True, help_text="Where home visits go, e.g. Las Condes, Vitacura.")
    faq = models.TextField(blank=True, help_text="Question on one line, answer on the next, a blank line between them.")
    hero_static = models.CharField(max_length=200, blank=True, help_text="Static path of the business page photo.")
    instagram_url = models.URLField(blank=True)
    results_url = models.URLField(blank=True, help_text="Link to the lab's results portal, shown at the top.")
    fonasa_level = models.PositiveSmallIntegerField(
        null=True, blank=True, choices=[(1, "Nivel 1"), (2, "Nivel 2"), (3, "Nivel 3")],
        help_text="Fonasa MLE agreement level. Fonasa prices then come from the public tariff for each exam's code. "
                  "Blank uses the lab's own Fonasa prices.")
    fonasa_bonus_from_price = models.BooleanField(
        default=False,
        help_text="The lab's published prices are before the Fonasa bono. A Fonasa patient pays the lab's Fonasa "
                  "price (or its private price when it has none) minus what Fonasa covers for the exam's code. "
                  "Takes precedence over the Fonasa level.")
    booking_policy = models.CharField(
        max_length=200, blank=True,
        help_text="Shown under the booking button, e.g. 'Puedes cambiar la hora o cancelar sin costo hasta el día anterior.'")
    track_visits = models.BooleanField(
        default=False, help_text="Record page visits and email opens (prospect demos).")
    show_online_payment = models.BooleanField(
        default=False, help_text="Shows a demo online payment after booking (Webpay, Mercado Pago, transfer). Nothing is charged.")
    deposit_percent = models.PositiveSmallIntegerField(
        default=0, help_text="Share of the total that can be paid as a deposit (abono). 0 turns deposits off.")
    deposit_min_clp = models.PositiveIntegerField(default=0, help_text="Smallest deposit, in pesos.")
    ask_for_review = models.BooleanField(
        default=False, help_text="After each completed visit, ask on WhatsApp how it went (needs the survey template).")
    google_review_url = models.URLField(
        blank=True, help_text="Google 'write a review' link, sent to patients who rate the visit 4 or 5.")
    deposit_required = models.BooleanField(
        default=False, help_text="A booking stays unconfirmed until its deposit (or the total) is paid.")

    @property
    def on_brand_color(self):
        """White or near-black, whichever reads better on the brand color (WCAG contrast 4.5)."""
        value = (self.brand_color or "").lstrip("#")
        if len(value) == 3:
            value = "".join(c * 2 for c in value)
        try:
            channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        except ValueError:
            return "#ffffff"
        linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        luminance = 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
        return "#ffffff" if 1.05 / (luminance + 0.05) >= 4.5 else "#111111"

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @cached_property
    def vocab(self):
        return vocab(self.business, self.home_visits)

    @cached_property
    def single_coverage(self):
        """The only active coverage, when there is just one: then the patient isn't asked for it."""
        coverages = list(self.coverages.filter(active=True)[:2])
        return coverages[0] if len(coverages) == 1 else None

    @property
    def details_title(self):
        parts = [] if self.single_coverage else [self.vocab.coverage_label]
        if self.home_visits:
            parts.append("dirección")
        return " y ".join(parts).capitalize() if parts else "Tus datos"

    @property
    def font_family(self):
        name = FONTS.get(self.font, FONTS["system"])[0]
        return "system-ui, -apple-system, 'Segoe UI', sans-serif" if self.font == "system" else f"'{name}', system-ui, sans-serif"

    @property
    def font_query(self):
        return FONTS.get(self.font, FONTS["system"])[1]

    @property
    def radius(self):
        return "3px" if self.corners == self.Corners.SQUARE else "12px"

    @property
    def radius_small(self):
        return "2px" if self.corners == self.Corners.SQUARE else "10px"

    @property
    def pill(self):
        return "3px" if self.corners == self.Corners.SQUARE else "999px"

    @property
    def faq_items(self):
        items = []
        for block in self.faq.strip().split("\n\n"):
            lines = [line.strip() for line in block.strip().splitlines() if line.strip()]
            if len(lines) >= 2:
                items.append((lines[0], " ".join(lines[1:])))
        return items

    @property
    def highlight_list(self):
        return [line.strip() for line in self.highlights.splitlines() if line.strip()]

    @property
    def whatsapp_url(self):
        digits = "".join(ch for ch in self.whatsapp if ch.isdigit())
        return f"https://wa.me/{digits}" if digits else ""

    @property
    def public_url(self):
        return settings.LAB_URL_TEMPLATE.format(slug=self.slug).rstrip("/")

    def absolute_url(self, name, *args):
        """Full link to one of the lab's pages, right whether or not this request came in by path."""
        path, prefix = reverse(name, args=args), get_script_prefix()
        if prefix != "/" and path.startswith(prefix):
            path = "/" + path[len(prefix):]
        return self.public_url + path

    @property
    def takes_payments(self):
        return self.show_online_payment or (self.deposit_required and self.deposit_percent > 0)

    def deposit_for(self, total):
        """Deposit for a booking of this total, rounded to hundreds; 0 when deposits are off."""
        if not self.deposit_percent or not total:
            return 0
        amount = max(self.deposit_min_clp, round(total * self.deposit_percent / 100, -2))
        return min(int(amount), total)

    @property
    def share_url(self):
        return self.absolute_url("start")

    @property
    def share_image_url(self):
        from .share import version
        return f"{self.absolute_url('share_image')}?v={version(self)}"

    @property
    def share_title(self):
        return f"{self.name} · {self.headline or self.vocab.title}"

    @property
    def share_description(self):
        if self.about:
            return self.about
        if self.business == self.Business.LAB:
            return (f"Sube tu orden médica, revisa el precio y agenda tu toma de muestras"
                    f"{' a domicilio' if self.home_visits else ''} con {self.name}. Te confirmamos por WhatsApp.")
        where = " a domicilio" if self.home_visits else ""
        return (f"Revisa los precios y reserva tu {self.vocab.visit}{where} con {self.name} en línea, a cualquier "
                f"hora. Te confirmamos por WhatsApp.")

    def clean(self):
        if self.slug in RESERVED_SLUGS:
            raise ValidationError({"slug": "Esa dirección está reservada. Elige otra."})


class OpeningHours(models.Model):
    class Weekday(models.IntegerChoices):
        MONDAY = 0, "Lunes"
        TUESDAY = 1, "Martes"
        WEDNESDAY = 2, "Miércoles"
        THURSDAY = 3, "Jueves"
        FRIDAY = 4, "Viernes"
        SATURDAY = 5, "Sábado"
        SUNDAY = 6, "Domingo"

    lab = models.ForeignKey(Lab, on_delete=models.CASCADE, related_name="opening_hours")
    weekday = models.PositiveSmallIntegerField(choices=Weekday.choices)
    opens = models.TimeField()
    closes = models.TimeField(help_text="The last visit starts one hour before this.")

    class Meta:
        ordering = ["weekday", "opens"]
        verbose_name_plural = "opening hours"

    def __str__(self):
        return f"{self.get_weekday_display()} {self.opens:%H:%M}-{self.closes:%H:%M}"



class LabMember(models.Model):
    lab = models.ForeignKey(Lab, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lab_memberships")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["lab", "user"], name="unique_lab_member")]

    def __str__(self):
        return f"{self.user} @ {self.lab}"


def _minutes(value):
    return value.hour * 60 + value.minute


class Nurse(models.Model):
    lab = models.ForeignKey(Lab, on_delete=models.CASCADE, related_name="nurses")
    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=40, blank=True)
    is_active = models.BooleanField(default=True)
    access_token = models.CharField(max_length=40, blank=True, db_index=True,
                                    help_text="Secret part of her route link. Clear it to make the old link stop working.")

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def route_token(self):
        if not self.access_token:
            self.access_token = secrets.token_urlsafe(16)
            self.save(update_fields=["access_token"])
        return self.access_token

    def shift_on(self, day):
        """Working minutes after midnight on that day, or None when she doesn't work."""
        blocks = [b for b in self.schedule.all() if b.weekday == day.weekday()]
        if not blocks:
            return None
        start, end = min(_minutes(b.starts) for b in blocks), max(_minutes(b.ends) for b in blocks)
        for off in self.time_off.filter(date=day):
            if off.starts is None or off.ends is None:
                return None
            off_start, off_end = _minutes(off.starts), _minutes(off.ends)
            if off_start <= start:
                start = max(start, off_end)
            else:
                end = min(end, off_start)
        return (start, end) if start < end else None


class NurseSchedule(models.Model):
    nurse = models.ForeignKey(Nurse, on_delete=models.CASCADE, related_name="schedule")
    weekday = models.PositiveSmallIntegerField(choices=OpeningHours.Weekday.choices)
    starts = models.TimeField()
    ends = models.TimeField()

    class Meta:
        ordering = ["weekday", "starts"]

    def __str__(self):
        return f"{self.nurse} {self.get_weekday_display()} {self.starts:%H:%M}-{self.ends:%H:%M}"


class NurseTimeOff(models.Model):
    nurse = models.ForeignKey(Nurse, on_delete=models.CASCADE, related_name="time_off")
    date = models.DateField()
    starts = models.TimeField(null=True, blank=True, help_text="Leave both times blank for the whole day.")
    ends = models.TimeField(null=True, blank=True)

    class Meta:
        ordering = ["date"]
        verbose_name_plural = "nurse time off"

    def __str__(self):
        return f"{self.nurse} {self.date}"


class DemoEvent(models.Model):
    class Kind(models.TextChoices):
        VISIT = "visit", "Visit"
        EMAIL_OPEN = "email_open", "Email open"

    lab = models.ForeignKey(Lab, on_delete=models.CASCADE, related_name="demo_events")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    path = models.CharField(max_length=300, blank=True)
    source = models.CharField(max_length=40, blank=True, help_text="?src= of the link, or the email's tag.")
    visitor = models.CharField(max_length=32, blank=True, db_index=True, help_text="Random id kept in a cookie.")
    internal = models.BooleanField(default=False, help_text="Our own browsers, staff users or office IPs.")
    bot = models.BooleanField(default=False, help_text="Scripts, crawlers and email image proxies.")
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    device = models.CharField(max_length=10, blank=True)
    referer = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.lab.slug} {self.kind} {self.created_at:%Y-%m-%d %H:%M}"


class ScheduleBlock(models.Model):
    """A day or part of a day the business doesn't take bookings: vacations, a training, a van in the shop."""

    lab = models.ForeignKey(Lab, on_delete=models.CASCADE, related_name="blocks")
    date = models.DateField()
    starts = models.TimeField(null=True, blank=True, help_text="Leave both times blank for the whole day.")
    ends = models.TimeField(null=True, blank=True)
    reason = models.CharField(max_length=120, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "starts"]

    def __str__(self):
        return f"{self.lab} {self.date}{f' {self.starts:%H:%M}-{self.ends:%H:%M}' if self.starts and self.ends else ''}"

    @property
    def whole_day(self):
        return self.starts is None or self.ends is None

    def window(self):
        """(start, end) as aware datetimes."""
        start = timezone.make_aware(datetime.combine(self.date, time.min if self.whole_day else self.starts))
        end = timezone.make_aware(datetime.combine(self.date, time.max if self.whole_day else self.ends))
        return start, end
