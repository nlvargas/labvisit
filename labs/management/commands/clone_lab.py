from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalog.models import Coverage, Exam, Price, SampleContainer
from labs.models import FONTS, Lab, OpeningHours

# Settings copied from the source lab besides its catalog: fees, booking rules and how Fonasa prices are built.
COPIED = [
    "visit_base_fee_clp", "visit_fee_per_km_clp", "max_visit_km", "booking_days_ahead", "min_notice_hours",
    "service_base_min", "service_per_tube_min", "service_container_min", "travel_speed_kmh", "detour_factor",
    "fonasa_level", "fonasa_bonus_from_price",
]


class Command(BaseCommand):
    help = ("Creates or updates a lab as a copy of another one (catalog, prices, coverages, opening hours), "
            "with its own name, look and location. Used to give a prospect a demo with their branding.")

    def add_arguments(self, parser):
        parser.add_argument("slug")
        parser.add_argument("--name", required=True)
        parser.add_argument("--source", default="demo", help="Lab whose catalog and settings are copied.")
        parser.add_argument("--color", required=True)
        parser.add_argument("--font", default="system", choices=list(FONTS))
        parser.add_argument("--corners", default=Lab.Corners.ROUNDED, choices=Lab.Corners.values)
        parser.add_argument("--logo-static", default="")
        parser.add_argument("--lat", type=float, required=True)
        parser.add_argument("--lng", type=float, required=True)
        parser.add_argument("--phone", default="")
        parser.add_argument("--address", default="")
        parser.add_argument("--website", default="")
        parser.add_argument("--business", default=None, choices=Lab.Business.values,
                            help="Defaults to the source lab's.")
        parser.add_argument("--center", action="store_true",
                            help="Patients come to the center: no address, routes or visit fee.")

    @transaction.atomic
    def handle(self, *args, slug, name, source, color, font, corners, logo_static, lat, lng, phone, address,
               website, business=None, center=False, **options):
        src = Lab.objects.filter(slug=source).first()
        if src is None:
            raise CommandError(f"No lab '{source}'")
        if slug == source:
            raise CommandError("The copy needs its own slug")
        lab, created = Lab.objects.update_or_create(slug=slug, defaults={
            "name": name, "brand_color": color, "font": font, "corners": corners, "logo_static": logo_static,
            "latitude": lat, "longitude": lng, "phone": phone, "address_line": address, "website_url": website,
            "is_active": True, **{field: getattr(src, field) for field in COPIED},
            "business": business or src.business, "home_visits": src.home_visits and not center,
        })
        lab.opening_hours.all().delete()
        OpeningHours.objects.bulk_create(OpeningHours(lab=lab, weekday=h.weekday, opens=h.opens, closes=h.closes)
                                         for h in src.opening_hours.all())
        coverages = {}
        for cov in Coverage.objects.filter(lab=src):
            coverages[cov.pk], _ = Coverage.objects.update_or_create(
                lab=lab, name=cov.name, defaults={"kind": cov.kind, "position": cov.position, "active": cov.active})
        containers = {}
        for box in SampleContainer.objects.filter(lab=src):
            fields = {f.name: getattr(box, f.name) for f in SampleContainer._meta.concrete_fields
                      if f.name not in ("id", "lab", "name")}
            containers[box.pk], _ = SampleContainer.objects.update_or_create(lab=lab, name=box.name, defaults=fields)
        exams = 0
        for exam in Exam.objects.filter(lab=src, active=True):
            copy, _ = Exam.objects.update_or_create(lab=lab, name=exam.name, defaults={
                "synonyms": exam.synonyms, "sample_type": exam.sample_type, "fasting_hours": exam.fasting_hours,
                "prep_text": exam.prep_text, "fonasa_code": exam.fonasa_code, "active": True,
                "container": containers.get(exam.container_id),
            })
            for price in Price.objects.filter(exam=exam):
                Price.objects.update_or_create(exam=copy, coverage=coverages[price.coverage_id],
                                               defaults={"amount_clp": price.amount_clp})
            exams += 1
        Exam.objects.filter(lab=lab).exclude(name__in=Exam.objects.filter(lab=src, active=True).values("name")).update(active=False)
        self.stdout.write(self.style.SUCCESS(
            f"Lab '{slug}' {'created' if created else 'updated'} from '{source}': {exams} exams, "
            f"{len(coverages)} coverages, {lab.opening_hours.count()} opening days. {lab.public_url}"))
