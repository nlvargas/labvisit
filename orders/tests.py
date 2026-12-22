import io
import shutil
import tempfile
from datetime import date, datetime, time, timedelta
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from catalog.models import Coverage, Exam, Price
from catalog.templatetags.money import clp
from labs.geo import Place, distance_km, visit_fee
from labs.models import Lab, OpeningHours

from .matching import CatalogIndex, normalize, split_entry
from .models import Order, OrderLine
from .reader import FakeReader, shrink_image
from .rut import format_rut
from . import slots
from .calendar import visit_ics
from .search import suggest_exams
from . import services
from .services import build_quote, merge_prep, process_order

MEDIA = tempfile.mkdtemp()


class NormalizeTests(TestCase):
    def test_accents_case_punctuation(self):
        self.assertEqual(normalize("  Perfil Lipídico. "), "perfil lipidico")
        self.assertEqual(normalize("Ac. úrico"), "ac urico")
        self.assertEqual(normalize("V.D.R.L."), "vdrl")

    def test_split(self):
        self.assertEqual(split_entry("ELP + BUN"), ["ELP", "BUN"])
        self.assertEqual(split_entry("TSH, T4L; Glicemia"), ["TSH", "T4L", "Glicemia"])
        self.assertEqual(split_entry("Hemograma"), ["Hemograma"])


class MatchingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")
        cls.index = CatalogIndex(Exam.objects.filter(lab=cls.lab))

    def name(self, result):
        return Exam.objects.get(pk=result.exam_id).name if result.exam_id else None

    def test_exact_synonyms(self):
        for raw, expected in [("HMG", "Hemograma"), ("PBQ", "Perfil bioquímico"), ("T4L", "T4 libre"),
                              ("perfil lipídico", "Perfil lipídico"), ("Vit D", "Vitamina D")]:
            result = self.index.match(raw)
            self.assertEqual(self.name(result), expected, raw)
            self.assertEqual(result.confidence, 1.0)

    def test_fuzzy_misspelling(self):
        result = self.index.match("hemogrma completo")
        self.assertEqual(self.name(result), "Hemograma")
        self.assertGreater(result.confidence, 0.85)

    def test_unknown_exam_is_not_forced(self):
        result = self.index.match("Cariotipo")
        self.assertTrue(result.exam_id is None or result.confidence < 0.92)

    def test_digits_must_agree(self):
        self.assertEqual(self.name(self.index.match("Vitamina B12")), "Vitamina B12")
        self.assertEqual(self.name(self.index.match("Vitamina B-12")), "Vitamina B12")
        self.assertEqual(self.name(self.index.match("CA 19-9")), "CA 19-9")
        b12 = Exam.objects.get(lab=self.lab, name="Vitamina B12")
        index_without_b12 = CatalogIndex(Exam.objects.filter(lab=self.lab).exclude(pk=b12.pk))
        self.assertIsNone(index_without_b12.match("Vitamina B12").exam_id)

    def test_new_examples(self):
        for raw, expected in [("VIH", "VIH"), ("VDRL", "VDRL"), ("V.D.R.L.", "VDRL"), ("Ac. úrico", "Ácido úrico"), ("HbA1c", "Hemoglobina glicosilada")]:
            self.assertEqual(self.name(self.index.match(raw)), expected, raw)

    def test_short_abbreviation_does_not_match_loosely(self):
        result = self.index.match("XYZ")
        self.assertIsNone(result.exam_id)


@override_settings(MEDIA_ROOT=MEDIA, DEFAULT_LAB_SLUG="biodata", READER_PROVIDER="fake", JOBS_BACKEND="sync")
class FlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")
        cls.other_lab = Lab.objects.create(name="Otro", slug="otro")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def upload(self):
        file = SimpleUploadedFile("orden.jpg", b"fake-image", content_type="image/jpeg")
        response = self.client.post(reverse("start"), {"file": file})
        order = Order.objects.get()
        self.assertRedirects(response, reverse("order", args=[order.public_id]))
        return order

    def test_upload_reads_and_preselects(self):
        order = self.upload()
        self.assertEqual(order.status, Order.Status.READY)
        selected = set(order.selected_exams().values_list("name", flat=True))
        self.assertTrue({"Hemograma", "Perfil bioquímico", "TSH", "T4 libre", "Orina completa"} <= selected)
        self.assertTrue(order.lines.filter(legible=False, selected=False).exists())
        order.coverage = Coverage.objects.get(lab=self.lab, kind="fonasa")
        order.address, order.visit_fee_clp = "Los Leones 10", 18000
        order.save()
        response = self.client.get(reverse("exams", args=[order.public_id]))
        self.assertContains(response, "leído como «HMG»")
        self.assertContains(response, 'class="line-price"')
        self.assertNotContains(response, "<tbody>")
        self.assertContains(response, "data-exams-total")
        self.assertEqual(order.patient_rut, "11.111.111-1")
        self.assertTrue(order.patient_rut_valid)
        self.assertContains(response, "Dra. María González")
        self.assertEqual(order.doctor_rut, "12.345.678-5")

    def test_background_upload_returns_json(self):
        file = SimpleUploadedFile("orden.jpg", b"fake-image", content_type="image/jpeg")
        response = self.client.post(reverse("start"), {"file": file}, HTTP_ACCEPT="application/json")
        order = Order.objects.get()
        self.assertEqual(response.json(), {"url": reverse("order", args=[order.public_id])})
        bad = SimpleUploadedFile("orden.txt", b"hola", content_type="text/plain")
        response = self.client.post(reverse("start"), {"file": bad}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("error", response.json())

    def test_order_created_before_its_file(self):
        data = self.client.post(reverse("start_upload")).json()
        order = Order.objects.get()
        self.assertEqual(data["id"], str(order.public_id))
        self.assertTrue(order.awaiting_file)
        page = self.client.get(data["url"])
        self.assertContains(page, "Subiendo tu orden")
        self.assertContains(page, "data-pending-upload")
        file = SimpleUploadedFile("orden.jpg", b"fake-image", content_type="image/jpeg")
        self.assertEqual(self.client.post(data["upload"], {"file": file}).json(), {"ok": True})
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.READY)
        self.assertTrue(order.lines.exists())
        again = SimpleUploadedFile("orden.jpg", b"fake-image", content_type="image/jpeg")
        self.assertEqual(self.client.post(data["upload"], {"file": again}).status_code, 200)

    def test_late_file_rejected_or_lost_falls_back_to_manual(self):
        data = self.client.post(reverse("start_upload")).json()
        bad = SimpleUploadedFile("orden.txt", b"hola", content_type="text/plain")
        self.assertEqual(self.client.post(data["upload"], {"file": bad}).status_code, 400)
        self.assertContains(self.client.get(data["url"]), "No recibimos el archivo de tu orden")
        lost = Order.objects.create(lab=self.lab)
        Order.objects.filter(pk=lost.pk).update(created_at=timezone.now() - timedelta(minutes=10))
        response = self.client.get(reverse("order_status", args=[lost.public_id]))
        self.assertEqual(response["HX-Refresh"], "true")
        lost.refresh_from_db()
        self.assertTrue(lost.is_manual)

    def test_phone_prefix(self):
        from .forms import BookingForm, split_phone

        def clean(country, number):
            form = BookingForm({"slot": "x", "phone_country": country, "contact_phone": number}, ask_phone=True)
            return form.cleaned_data["contact_phone"] if form.is_valid() else None

        self.assertEqual(clean("56", "1234 5678"), "+56912345678")
        self.assertEqual(clean("56", "9 1234 5678"), "+56912345678")
        self.assertEqual(clean("56", "+56 9 1234 5678"), "+56912345678")
        self.assertEqual(clean("56", "22 345 6789"), "+56223456789")
        self.assertEqual(clean("54", "11 2345 6789"), "+541123456789")
        self.assertIsNone(clean("56", "1234"))
        self.assertEqual(split_phone("+56912345678"), ("56", "12345678"))
        self.assertEqual(split_phone("+541123456789"), ("54", "1123456789"))
        self.assertEqual(split_phone(""), ("56", ""))

    def test_resume_file_progress_and_doubtful_first(self):
        from .views import visit_progress
        order = self.upload()
        self.assertRedirects(self.client.get(reverse("resume", args=[order.public_id])),
                             reverse("order", args=[order.public_id]))
        order.coverage = Coverage.objects.get(lab=self.lab, kind="fonasa")
        order.address, order.visit_fee_clp = "Los Leones 10", 18000
        order.save()
        self.assertRedirects(self.client.get(reverse("resume", args=[order.public_id])),
                             reverse("schedule", args=[order.public_id]), fetch_redirect_response=False)
        response = self.client.get(reverse("exams", args=[order.public_id]))
        self.assertContains(response, reverse("order_file", args=[order.public_id]))
        names = [line.raw_text for line in response.context["lines"]]
        self.assertEqual(names[0], "Gl...ina")  # the unreadable line comes first
        self.assertEqual(self.client.get(reverse("order_file", args=[order.public_id])).status_code, 302)
        prefetch = self.client.get(reverse("schedule", args=[order.public_id]), HTTP_SEC_PURPOSE="prefetch")
        self.assertEqual(prefetch.status_code, 200)
        order.refresh_from_db()
        self.assertIsNone(order.schedule_seen_at)
        now = timezone.now()
        order.slot_start, order.booked_at = now + timedelta(hours=1), now
        self.assertEqual(visit_progress(order, now)["state"], "today")
        order.en_route_at, order.eta_at = now, now + timedelta(minutes=15)
        self.assertEqual(visit_progress(order, now)["state"], "en_route")
        order.completed_at = now
        self.assertEqual(visit_progress(order, now)["state"], "done")

    def test_patient_types_name_and_rut_when_the_order_lacks_them(self):
        order = Order.objects.create(lab=self.lab, status=Order.Status.READY, contact_phone="+56911112222",
                                     coverage=Coverage.objects.get(lab=self.lab, kind="fonasa"),
                                     address="Los Leones 10", visit_fee_clp=18000)
        services.add_exam(order, Exam.objects.get(lab=self.lab, name="Hemograma"))
        page = self.client.get(reverse("schedule", args=[order.public_id]))
        self.assertContains(page, "Datos del paciente")
        self.assertContains(self.client.get(reverse("start")), "7 días después de tu visita, o a los 90 días")
        start = slots.available_slots(self.lab)[0].slots[0]
        url = reverse("book", args=[order.public_id])
        response = self.client.post(url, {"slot": start.isoformat(), "patient_name": "Ana Pérez", "patient_rut": "11.111.111-2"})
        self.assertEqual(response.status_code, 422)
        self.assertContains(response, "dígito verificador", status_code=422)
        response = self.client.post(url, {"slot": start.isoformat(), "patient_name": " Ana   Pérez ", "patient_rut": "111111111"})
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual((order.patient_name, order.patient_rut, order.patient_rut_valid), ("Ana Pérez", "11.111.111-1", True))
        self.assertNotContains(self.client.get(reverse("schedule", args=[order.public_id])), "Datos del paciente")

    def test_rejects_unsupported_file(self):
        file = SimpleUploadedFile("orden.txt", b"hola", content_type="text/plain")
        response = self.client.post(reverse("start"), {"file": file})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Order.objects.exists())

    def test_toggle_add_and_quote(self):
        order = self.upload()
        line = order.lines.get(exam__name="TSH")
        self.client.post(reverse("toggle_line", args=[order.public_id, line.pk]))
        line.refresh_from_db()
        self.assertFalse(line.selected)

        insulin = Exam.objects.get(lab=self.lab, name="Insulina basal")
        self.client.post(reverse("add_exam", args=[order.public_id, insulin.pk]))
        self.assertTrue(order.lines.filter(exam=insulin, origin=OrderLine.Origin.ADDED, selected=True).exists())

        coverage = Coverage.objects.get(lab=self.lab, kind="fonasa")
        self.assertRedirects(self.client.get(reverse("schedule", args=[order.public_id])),
                             reverse("order", args=[order.public_id]))
        self.assertRedirects(self.client.get(reverse("exams", args=[order.public_id])),
                             reverse("order", args=[order.public_id]))
        response = self.client.post(reverse("order_details", args=[order.public_id]), {
            "coverage": coverage.pk, "address": "Plaza de Armas, Santiago", "apartment": "Depto 504",
            "latitude": "-33.4378", "longitude": "-70.6505", "phone_country": "56", "contact_phone": "1234 5678",
        })
        self.assertRedirects(response, reverse("exams", args=[order.public_id]))
        order.refresh_from_db()
        self.assertAlmostEqual(order.distance_km, 2.3, delta=0.2)
        self.assertEqual(order.visit_fee_clp, 19500)
        response = self.client.get(reverse("exams", args=[order.public_id]))
        self.assertContains(response, "Revisa tus exámenes")
        self.assertContains(response, "Visita a domicilio")
        self.assertContains(response, "$19.500")
        self.assertContains(response, "Depto 504")
        self.assertContains(response, "Insulina basal")
        line = order.lines.get(exam__name="Hemograma")
        partial = self.client.post(reverse("toggle_line", args=[order.public_id, line.pk]), HTTP_HX_REQUEST="true")
        self.assertContains(partial, 'id="price" hx-swap-oob="true"')
        self.client.post(reverse("toggle_line", args=[order.public_id, line.pk]))

        response = self.client.get(reverse("schedule", args=[order.public_id]))
        self.assertNotContains(response, "Cómo prepararte")
        self.assertContains(response, "Elige el horario")
        self.assertContains(response, "Te confirmamos por WhatsApp al +56912345678")
        self.assertNotContains(response, 'name="contact_phone"')
        order.refresh_from_db()
        self.assertIsNotNone(order.schedule_seen_at)

        start = slots.available_slots(self.lab)[0].slots[0]
        response = self.client.post(reverse("book", args=[order.public_id]), {"slot": start.isoformat()})
        self.assertRedirects(response, reverse("schedule", args=[order.public_id]) + "#booking")
        order.refresh_from_db()
        self.assertEqual(order.slot_start, start)
        self.assertEqual(order.contact_phone, "+56912345678")
        booked = self.client.get(reverse("schedule", args=[order.public_id]))
        self.assertContains(booked, "Visita reservada")
        self.assertContains(booked, "Ayuno de 12 horas")

        other = Order.objects.create(lab=self.lab)
        response = self.client.post(reverse("book", args=[other.public_id]),
                                    {"slot": start.isoformat(), "contact_phone": "+56 9 1234 5678"})
        self.assertEqual(response.status_code, 302)

    def test_schedule_explains_why_it_cannot_show(self):
        order = Order.objects.create(lab=self.lab, status=Order.Status.READY)
        response = self.client.get(reverse("schedule", args=[order.public_id]), follow=True)
        self.assertContains(response, "cómo vas a pagar y dónde")
        order.coverage = Coverage.objects.get(lab=self.lab, kind="fonasa")
        order.address, order.visit_fee_clp = "Los Leones 10", 18000
        order.save()
        response = self.client.get(reverse("schedule", args=[order.public_id]), follow=True)
        self.assertContains(response, "Marca al menos un examen")
        self.assertContains(response, "Revisa tus exámenes")

    def test_details_step_shows_reading_status(self):
        file = SimpleUploadedFile("orden.jpg", b"fake-image", content_type="image/jpeg")
        order = Order.objects.create(lab=self.lab, file=file, content_type="image/jpeg")
        page = self.client.get(reverse("order", args=[order.public_id]))
        self.assertContains(page, "¿Cuál es tu sistema previsional de salud?")
        self.assertContains(page, "Leyendo tu orden")
        self.assertNotContains(page, "Hemograma")
        self.assertEqual(self.client.get(reverse("order_status", args=[order.public_id])).status_code, 204)
        order.status = Order.Status.READY
        order.save()
        self.assertContains(self.client.get(reverse("order_status", args=[order.public_id])), "Leímos tu orden")

    def test_manual_order_searches_exams_on_details_step(self):
        response = self.client.post(reverse("start_manual"))
        order = Order.objects.latest("created_at")
        page = self.client.get(response.url)
        self.assertContains(page, "¿Qué exámenes te pidieron?")
        self.assertContains(page, 'id="q"')
        self.assertNotContains(page, "Tu orden médica")
        exam = Exam.objects.get(lab=self.lab, name="Hemograma")
        order.coverage = Coverage.objects.filter(lab=self.lab).first()
        order.save()
        added = self.client.post(reverse("add_exam", args=[order.public_id, exam.pk]),
                                 HTTP_HX_REQUEST="true", HTTP_X_STEP="details")
        self.assertContains(added, "Hemograma")
        self.assertNotContains(added, 'id="price"')
        self.assertContains(self.client.get(response.url), "Hemograma")

    def test_out_of_range_address_is_rejected(self):
        order = Order.objects.create(lab=self.lab, status=Order.Status.READY)
        coverage = Coverage.objects.get(lab=self.lab, kind="fonasa")
        response = self.client.post(reverse("order_details", args=[order.public_id]), {
            "coverage": coverage.pk, "address": "Rancagua", "latitude": "-34.17", "longitude": "-70.74",
        })
        self.assertContains(response, "Por ahora no llegamos a esa dirección")
        response = self.client.post(reverse("order_details", args=[order.public_id]), {
            "coverage": coverage.pk, "address": "Rancagua", "latitude": "-34.17", "longitude": "-70.74",
        }, HTTP_HX_REQUEST="true")
        self.assertContains(response, "Por ahora no llegamos")
        order.refresh_from_db()
        self.assertTrue(order.out_of_range)
        self.assertFalse(order.has_details)

    def submit_typed_address(self, address, place):
        order = Order.objects.create(lab=self.lab, status=Order.Status.READY)
        coverage = Coverage.objects.get(lab=self.lab, kind="fonasa")
        with mock.patch("orders.forms.geocode", return_value=place) as geocode:
            response = self.client.post(reverse("order_details", args=[order.public_id]), {
                "coverage": coverage.pk, "address": address, "contact_phone": "12345678"})
        geocode.assert_called_once()
        order.refresh_from_db()
        return order, response

    def test_typed_address_is_located(self):
        place = Place(-33.43, -70.62, "Los Leones 100, Providencia", "pid", ("premise",))
        order, response = self.submit_typed_address("Los Leones 100, Providencia", place)
        self.assertRedirects(response, reverse("exams", args=[order.public_id]))
        self.assertEqual((order.latitude, order.address_place_id), (-33.43, "pid"))
        self.assertIsNotNone(order.distance_km)

    def test_typed_address_google_cannot_find_continues(self):
        order, response = self.submit_typed_address("Pasaje nuevo 12, Providencia", None)
        self.assertRedirects(response, reverse("exams", args=[order.public_id]))
        self.assertEqual(order.address, "Pasaje nuevo 12, Providencia")
        self.assertIsNone(order.latitude)
        self.assertEqual(order.visit_fee_clp, self.lab.visit_base_fee_clp)

    def test_vague_match_far_away_is_ignored(self):
        order, response = self.submit_typed_address("Pasaje Los Aromos", Place(-34.17, -70.74, "Rancagua", "pid", ("route",)))
        self.assertRedirects(response, reverse("exams", args=[order.public_id]))
        self.assertIsNone(order.latitude)

    def test_typed_address_out_of_range_is_rejected(self):
        order, response = self.submit_typed_address("Brasil 100, Rancagua", Place(-34.17, -70.74, "Rancagua", "pid", ("premise",)))
        self.assertContains(response, "Por ahora no llegamos a esa dirección")

    def test_search_marks_selected(self):
        order = self.upload()
        response = self.client.get(reverse("search_exams", args=[order.public_id]), {"q": "glic"})
        self.assertContains(response, "Glicemia")
        self.assertContains(response, "data-add-exam")
        response = self.client.get(reverse("search_exams", args=[order.public_id]), {"q": "hemograma"})
        self.assertContains(response, "Ya está en tu lista")

    def test_details_saved_while_reading(self):
        order = Order.objects.create(lab=self.lab, status=Order.Status.READING, content_type="image/jpeg")
        page = self.client.get(reverse("order", args=[order.public_id]))
        self.assertContains(page, "Mientras tanto")
        coverage = Coverage.objects.get(lab=self.lab, kind="isapre")
        response = self.client.post(reverse("order_details", args=[order.public_id]), {"coverage": coverage.pk},
                                    HTTP_HX_REQUEST="true")
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.coverage, coverage)
        self.assertEqual(order.address, "")

    def test_reading_keeps_details_saved_meanwhile(self):
        coverage = Coverage.objects.get(lab=self.lab, kind="fonasa")

        def read_while_patient_answers(reader_self, data, mime_type):
            Order.objects.filter(pk=order.pk).update(coverage=coverage, address="Av. Italia 1000", visit_fee_clp=19000)
            return original_read(reader_self, data, mime_type)

        original_read = FakeReader.read
        order = Order.objects.create(lab=self.lab, file=SimpleUploadedFile("o.jpg", b"x"), content_type="image/jpeg")
        with mock.patch.object(FakeReader, "read", read_while_patient_answers):
            process_order(order.pk)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.READY)
        self.assertEqual((order.coverage, order.address, order.visit_fee_clp), (coverage, "Av. Italia 1000", 19000))

    def booked_order(self, **fields):
        defaults = dict(lab=self.lab, status=Order.Status.READY, patient_rut="11.111.111-1", patient_rut_valid=True,
                        coverage=Coverage.objects.get(lab=self.lab, kind="isapre"), isapre="Colmena",
                        address="Av. Italia 1000, Providencia", latitude=-33.44, longitude=-70.62, distance_km=2.1,
                        apartment="Depto 504", visit_fee_clp=15000, slot_start=timezone.now(), booked_at=timezone.now())
        defaults.update(fields)
        return Order.objects.create(**defaults)

    def test_reading_prefills_details_from_last_booking(self):
        previous = self.booked_order()
        order = Order.objects.create(lab=self.lab, file=SimpleUploadedFile("o.jpg", b"x"), content_type="image/jpeg")
        process_order(order.pk)
        order.refresh_from_db()
        self.assertTrue(order.details_prefilled)
        self.assertEqual((order.coverage, order.isapre), (previous.coverage, "Colmena"))
        self.assertEqual((order.address, order.apartment, order.latitude), (previous.address, "Depto 504", -33.44))
        self.assertIsNotNone(order.visit_fee_clp)
        response = self.client.get(reverse("order_status", args=[order.public_id]))
        self.assertEqual(response["HX-Refresh"], "true")
        page = self.client.get(reverse("order", args=[order.public_id]))
        self.assertContains(page, "tu última reserva")
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        self.client.post(reverse("order_details", args=[order.public_id]), {"coverage": fonasa.pk},
                         HTTP_HX_REQUEST="true")
        order.refresh_from_db()
        self.assertEqual((order.coverage, order.isapre), (fonasa, ""))

    def test_prefill_keeps_what_the_patient_already_chose(self):
        self.booked_order()
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        order = Order.objects.create(lab=self.lab, file=SimpleUploadedFile("o.jpg", b"x"), content_type="image/jpeg",
                                     coverage=fonasa)
        process_order(order.pk)
        order.refresh_from_db()
        self.assertEqual(order.coverage, fonasa)
        self.assertEqual(order.address, "Av. Italia 1000, Providencia")

    def test_no_prefill_without_a_previous_booking(self):
        self.booked_order(patient_rut="12.345.678-5")
        self.booked_order(slot_start=None, booked_at=None)
        self.booked_order(lab=self.other_lab)
        order = Order.objects.create(lab=self.lab, file=SimpleUploadedFile("o.jpg", b"x"), content_type="image/jpeg")
        process_order(order.pk)
        order.refresh_from_db()
        self.assertFalse(order.details_prefilled)
        self.assertIsNone(order.coverage)
        self.assertEqual(order.address, "")
        response = self.client.get(reverse("order_status", args=[order.public_id]))
        self.assertFalse(response.has_header("HX-Refresh"))

    def test_order_from_other_lab_is_hidden(self):
        order = Order.objects.create(lab=self.other_lab, status=Order.Status.READY)
        response = self.client.get(reverse("order", args=[order.public_id]))
        self.assertEqual(response.status_code, 404)


class QuoteAndPrepTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")

    def test_quote_sums_and_flags_missing(self):
        coverage = Coverage.objects.get(lab=self.lab, kind="isapre")
        new = Exam.objects.create(lab=self.lab, name="Examen sin precio")
        exams = [Exam.objects.get(lab=self.lab, name="Hemograma"), Exam.objects.get(lab=self.lab, name="TSH"), new]
        quote = build_quote(exams, coverage)
        self.assertEqual(quote.total_clp, 7605 + 11130)
        self.assertEqual(build_quote(exams, coverage, 25000).total_clp, 7605 + 11130 + 25000)
        self.assertTrue(quote.missing_prices)

    def test_fonasa_quote_uses_the_mle_copay_of_the_lab_level(self):
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        hemograma = Exam.objects.get(lab=self.lab, name="Hemograma")
        electrolitos = Exam.objects.get(lab=self.lab, name="Electrolitos plasmáticos")
        ldl = Exam.objects.get(lab=self.lab, name="Colesterol LDL")
        quote = build_quote([hemograma, electrolitos, ldl], fonasa)
        self.assertEqual([l.amount_clp for l in quote.lines], [3480, 1450 * 3, 3310])
        self.lab.fonasa_level = 1
        self.lab.save()
        fonasa.refresh_from_db()
        self.assertEqual(build_quote([hemograma], fonasa).lines[0].amount_clp, 1580)
        self.lab.fonasa_level = None
        self.lab.save()
        fonasa.refresh_from_db()
        self.assertEqual(build_quote([hemograma], fonasa).lines[0].amount_clp, 5070)
        isapre = Coverage.objects.get(lab=self.lab, kind="isapre")
        self.assertEqual(build_quote([hemograma], isapre).lines[0].amount_clp, 7605)

    def test_fonasa_bonus_is_taken_off_the_published_price(self):
        from catalog import fonasa as tariff
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        hemograma = Exam.objects.get(lab=self.lab, name="Hemograma")
        electrolitos = Exam.objects.get(lab=self.lab, name="Electrolitos plasmáticos")
        Lab.objects.filter(pk=self.lab.pk).update(fonasa_bonus_from_price=True)
        fonasa.refresh_from_db()
        quote = build_quote([hemograma, electrolitos], fonasa)
        self.assertEqual(tariff.bonus("0301045"), 1590)
        self.assertEqual(quote.lines[0].amount_clp, 5070 - 1590)
        published = Price.objects.get(exam=electrolitos, coverage=fonasa).amount_clp
        bonus = tariff.bonus(electrolitos.fonasa_code)
        self.assertEqual(quote.lines[1].amount_clp, published - min(bonus, published))
        self.assertEqual(quote.fonasa_bonus_clp, 1590 + min(bonus, published))
        Price.objects.filter(exam=hemograma, coverage=fonasa).delete()
        particular, _ = Coverage.objects.get_or_create(lab=self.lab, kind="private", defaults={"name": "Particular"})
        Price.objects.update_or_create(exam=hemograma, coverage=particular, defaults={"amount_clp": 7605})
        self.assertEqual(build_quote([hemograma], fonasa).lines[0].amount_clp, 7605 - 1590)
        isapre = Coverage.objects.get(lab=self.lab, kind="isapre")
        self.assertEqual(build_quote([hemograma], isapre).fonasa_bonus_clp, 0)

    def test_fonasa_codes_parse(self):
        from catalog import fonasa
        self.assertEqual(fonasa.parse_codes("03-02-100 0302101"), [("0302100", 1), ("0302101", 1)])
        self.assertEqual(fonasa.parse_codes("0302032x3"), [("0302032", 3)])
        self.assertIsNone(fonasa.copay("0302100 9999999", 2))
        self.assertIsNone(fonasa.copay("", 2))

    def test_prep_takes_longest_fasting_and_dedupes(self):
        exams = list(Exam.objects.filter(lab=self.lab, name__in=["Glicemia", "Perfil lipídico", "Orina completa", "Urocultivo"]))
        prep = merge_prep(exams)
        self.assertEqual(prep.fasting_hours, 12)
        self.assertEqual(len(prep.instructions), 1)


class ShrinkImageTests(TestCase):
    def test_large_image_is_resized(self):
        buf = io.BytesIO()
        Image.new("RGB", (4000, 3000), "white").save(buf, "PNG")
        data, mime = shrink_image(buf.getvalue(), "image/png")
        self.assertEqual(mime, "image/jpeg")
        self.assertEqual(max(Image.open(io.BytesIO(data)).size), 2000)

    def test_pdf_untouched(self):
        self.assertEqual(shrink_image(b"%PDF", "application/pdf"), (b"%PDF", "application/pdf"))


@override_settings(MEDIA_ROOT=MEDIA, DEFAULT_LAB_SLUG="biodata", READER_PROVIDER="fake", JOBS_BACKEND="sync")
class FailureTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))

    def test_failed_reading_can_be_retried(self):
        file = SimpleUploadedFile("orden.jpg", b"x", content_type="image/jpeg")
        with mock.patch("orders.reader.FakeReader.read", side_effect=TimeoutError("slow")):
            self.client.post(reverse("start"), {"file": file})
        order = Order.objects.get()
        self.assertEqual(order.status, Order.Status.FAILED)
        self.assertContains(self.client.get(reverse("order", args=[order.public_id])), "Intentar leerla de nuevo")
        self.client.post(reverse("retry_order", args=[order.public_id]))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.READY)


class RutTests(TestCase):
    def test_valid_ruts_are_formatted(self):
        self.assertEqual(format_rut("11111111-1"), "11.111.111-1")
        self.assertEqual(format_rut("12.345.678-5"), "12.345.678-5")
        self.assertEqual(format_rut("10.000.013-k"), "10.000.013-K")

    def test_invalid_or_missing(self):
        self.assertEqual(format_rut("12.345.678-9"), "")
        self.assertEqual(format_rut(""), "")
        self.assertEqual(format_rut("abc"), "")


class SuggestTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.exams = list(Exam.objects.filter(lab__slug="biodata", active=True))

    def names(self, q):
        return [s.exam.name for s in suggest_exams(self.exams, q)]

    def test_prefix_first(self):
        self.assertEqual(self.names("glic")[0], "Glicemia")

    def test_accent_insensitive(self):
        self.assertIn("Ácido úrico", self.names("acido"))

    def test_synonym_shows_alias(self):
        suggestion = suggest_exams(self.exams, "hmg")[0]
        self.assertEqual(suggestion.exam.name, "Hemograma")
        self.assertEqual(suggestion.alias, "hmg")

    def test_exact_synonym_wins(self):
        self.assertEqual(self.names("pcr")[0], "Proteína C reactiva")

    def test_typo(self):
        self.assertIn("Hemograma", self.names("hemogrma"))

    def test_digits(self):
        self.assertEqual(self.names("b12")[0], "Vitamina B12")
        self.assertNotIn("Vitamina D", self.names("vitamina b12"))


class GeoTests(TestCase):
    def test_distance(self):
        self.assertAlmostEqual(distance_km(-33.4489, -70.6693, -33.0472, -71.6127), 98, delta=3)

    def test_visit_fee(self):
        lab = Lab(visit_base_fee_clp=18000, visit_fee_per_km_clp=500, max_visit_km=25)
        self.assertEqual(visit_fee(lab, 0.0), 18000)
        self.assertEqual(visit_fee(lab, 2.6), 19500)
        self.assertEqual(visit_fee(lab, 20.0), 28000)
        self.assertIsNone(visit_fee(lab, 30.0))
        self.assertEqual(visit_fee(lab, None), 18000)


class SlotTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.lab = Lab.objects.create(name="Lab", slug="lab", booking_days_ahead=2, min_notice_hours=1)
        OpeningHours.objects.create(lab=cls.lab, weekday=0, opens=time(8), closes=time(12))
        OpeningHours.objects.create(lab=cls.lab, weekday=1, opens=time(9), closes=time(11, 30))

    def now(self):
        # Monday 2026-10-19 at 09:30 in Santiago
        return timezone.make_aware(datetime(2026, 10, 19, 9, 30))

    def test_hourly_slots_within_opening_hours_and_notice(self):
        days = slots.available_slots(self.lab, now=self.now())
        self.assertEqual([d.date for d in days], [date(2026, 10, 19), date(2026, 10, 20)])
        self.assertEqual([s.hour for s in days[0].slots], [11])
        self.assertEqual([s.hour for s in days[1].slots], [9, 10])

    def test_capacity_without_coordinates_is_one_visit_per_nurse(self):
        from labs.models import Nurse, NurseSchedule
        start = timezone.make_aware(datetime(2026, 10, 20, 9))
        first, second, third = (Order.objects.create(lab=self.lab) for _ in range(3))
        self.assertTrue(slots.book(first, start, now=self.now()))
        self.assertFalse(slots.book(second, start, now=self.now()))
        self.assertTrue(slots.book(first, start, now=self.now()))
        for name in ("Ana", "Bea"):
            nurse = Nurse.objects.create(lab=self.lab, name=name)
            NurseSchedule.objects.create(nurse=nurse, weekday=1, starts=time(9), ends=time(11, 30))
        self.assertTrue(slots.book(second, start, now=self.now()))
        self.assertFalse(slots.book(third, start, now=self.now()))
        self.assertFalse(slots.book(third, timezone.make_aware(datetime(2026, 10, 20, 7)), now=self.now()))

    def test_labels(self):
        start = timezone.make_aware(datetime(2026, 10, 20, 9))
        self.assertEqual(slots.hour_label(start), "09:00 a 10:00")
        self.assertEqual(slots.slot_label(start), "martes 20 de octubre, entre 09:00 y 10:00")
        self.assertEqual(slots.day_label(date(2026, 10, 22), today=date(2026, 10, 20)), "Jue 22 oct")

    @override_settings(LAB_URL_TEMPLATE="https://{slug}.lab.compile.cl")
    def test_public_url(self):
        self.assertEqual(self.lab.public_url, "https://lab.lab.compile.cl")


@override_settings(MEDIA_ROOT=MEDIA, RETENTION_DAYS=90, FILE_DAYS_AFTER_VISIT=7)
class PurgeTests(TestCase):
    def test_purges_old_files_messages_and_unbooked_orders(self):
        from whatsapp.models import Conversation, Message

        lab = Lab.objects.create(name="Lab", slug="lab")
        old = timezone.now() - timedelta(days=91)
        booked = Order.objects.create(lab=lab, slot_start=timezone.now())
        booked.file.save("o.jpg", io.BytesIO(b"x"))
        unbooked = Order.objects.create(lab=lab)
        recent = Order.objects.create(lab=lab)
        Order.objects.filter(pk__in=[booked.pk, unbooked.pk]).update(created_at=old)
        conversation = Conversation.objects.create(lab=lab, phone="569")
        Message.objects.create(conversation=conversation, direction="in", kind="text")
        Message.objects.filter(conversation=conversation).update(created_at=old)
        Conversation.objects.filter(pk=conversation.pk).update(updated_at=old)
        from routing.models import RoutePlan, SlotOffer
        SlotOffer.objects.create(order=booked, channel="web", slot_start=timezone.now())
        SlotOffer.objects.update(shown_at=old)
        fresh_offer = SlotOffer.objects.create(order=booked, channel="web", slot_start=timezone.now())
        superseded, kept = (RoutePlan.objects.create(lab=lab, date=old.date(), trigger="booking") for _ in range(2))
        RoutePlan.objects.update(created_at=old)

        visited = Order.objects.create(lab=lab, slot_start=timezone.now() - timedelta(days=8))
        visited.file.save("v.jpg", io.BytesIO(b"x"))
        upcoming = Order.objects.create(lab=lab, slot_start=timezone.now() - timedelta(days=6))
        upcoming.file.save("u.jpg", io.BytesIO(b"x"))

        call_command("purge_old_data", stdout=io.StringIO())

        visited.refresh_from_db()
        upcoming.refresh_from_db()
        self.assertEqual(visited.file.name, "")
        self.assertNotEqual(upcoming.file.name, "")
        booked.refresh_from_db()
        self.assertEqual(booked.file.name, "")
        self.assertFalse(Order.objects.filter(pk=unbooked.pk).exists())
        self.assertTrue(Order.objects.filter(pk=recent.pk).exists())
        self.assertFalse(Message.objects.exists())
        self.assertFalse(Conversation.objects.exists())
        self.assertEqual(list(SlotOffer.objects.all()), [fresh_offer])
        self.assertEqual(list(RoutePlan.objects.all()), [kept])


class GeminiRetryTests(TestCase):
    def make_reader(self, outcomes):
        from google.genai import errors

        from .reader import GeminiReader

        reader = GeminiReader.__new__(GeminiReader)
        reader.model, reader.fallback_models = "main", ["backup"]
        reader.rounds, reader.backoff_seconds, reader.deadline_seconds = 3, 1, 90
        calls = []

        def generate_content(model, contents, config):
            calls.append(model)
            outcome = outcomes.pop(0)
            if outcome == "busy":
                raise errors.APIError(503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}})
            return outcome

        reader.client = mock.Mock()
        reader.client.models.generate_content.side_effect = generate_content
        return reader, calls

    def test_waits_and_retries_when_all_models_are_busy(self):
        reader, calls = self.make_reader(["busy", "busy", "busy", "ok"])
        with mock.patch("orders.reader.time.sleep") as sleep:
            response, model = reader._generate([], None)
        self.assertEqual((response, model), ("ok", "backup"))
        self.assertEqual(calls, ["main", "backup", "main", "backup"])
        sleep.assert_called_once_with(1)

    def test_gives_up_after_the_last_round(self):
        from google.genai import errors

        reader, calls = self.make_reader(["busy"] * 6)
        with mock.patch("orders.reader.time.sleep"), self.assertRaises(errors.APIError):
            reader._generate([], None)
        self.assertEqual(len(calls), 6)


class IsapreFormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")

    def test_isapre_is_required_for_isapre_coverage(self):
        from .forms import OrderDetailsForm

        order = Order.objects.create(lab=self.lab, status=Order.Status.READY)
        isapre = Coverage.objects.get(lab=self.lab, kind="isapre")
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        data = {"coverage": isapre.pk, "address": "Plaza de Armas", "latitude": "-33.4378", "longitude": "-70.6505",
                "contact_phone": "912345678"}
        form = OrderDetailsForm(data, instance=order, lab=self.lab)
        self.assertIn("isapre", form.errors)
        form = OrderDetailsForm({**data, "isapre": "Banmédica"}, instance=order, lab=self.lab)
        self.assertTrue(form.is_valid())
        self.assertEqual(form.save().coverage_label, "Isapre Banmédica")
        form = OrderDetailsForm({**data, "coverage": fonasa.pk, "isapre": "Banmédica"}, instance=order, lab=self.lab)
        self.assertTrue(form.is_valid())
        self.assertEqual(form.save().isapre, "")
        self.assertFalse(Coverage.objects.filter(lab=self.lab, kind="private", active=True).exists())


class FastingAndCalendarTests(TestCase):
    def test_fasting_start(self):
        start = timezone.make_aware(datetime(2026, 10, 20, 9))
        self.assertEqual(slots.fasting_start(start, 12), "21:00 el día anterior")
        self.assertEqual(slots.fasting_start(start, 8), "01:00 ese día")
        self.assertEqual(slots.fasting_start(start, 0), "")

    def test_calendar_event(self):
        from .calendar import visit_ics
        from .services import Prep

        lab = Lab.objects.create(name="Lab", slug="lab")
        order = Order.objects.create(lab=lab, address="Plaza de Armas 444, Santiago",
                                     slot_start=timezone.make_aware(datetime(2026, 10, 20, 9)))
        ics = visit_ics(order, Prep(12, ["Llevar la orden"]))
        self.assertIn("DTSTART:20261020T120000Z", ics)
        self.assertIn("TRIGGER:-PT720M", ics)
        self.assertIn("LOCATION:Plaza de Armas 444\\, Santiago", ics)
        response = self.client.get(reverse("calendar_event", args=[order.public_id]), HTTP_HOST="lab.localhost")
        self.assertEqual(response["Content-Type"], "text/calendar; charset=utf-8")


class FillDemoVisitsTests(TestCase):
    def test_books_upcoming_days_once_and_drops_past_ones(self):
        call_command("seed_demo", slug="demo", name="Demo", stdout=io.StringIO())
        lab = Lab.objects.get(slug="demo")
        call_command("fill_demo_visits", stdout=io.StringIO())
        demo = Order.objects.filter(lab=lab, staff_notes="Visita de ejemplo del demo")
        first = demo.count()
        self.assertGreater(first, 0)
        self.assertFalse(demo.filter(slot_start__isnull=True).exists())
        call_command("fill_demo_visits", stdout=io.StringIO())
        self.assertEqual(demo.count(), first)
        demo.filter(pk=demo.first().pk).update(slot_start=timezone.now() - timedelta(days=2))
        call_command("fill_demo_visits", stdout=io.StringIO())
        self.assertEqual(demo.count(), first - 1)


@override_settings(MEDIA_ROOT=MEDIA, READER_PROVIDER="fake", JOBS_BACKEND="sync")
class CenterModeTests(TestCase):
    """Businesses where the patient comes to the center: no address, no visit fee, no routes."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")
        Lab.objects.filter(pk=cls.lab.pk).update(home_visits=False, business=Lab.Business.PHYSIO,
                                                 address_line="Av. Providencia 1234")

    def test_web_booking_without_address(self):
        page = self.client.get(reverse("start"))
        self.assertContains(page, "Reserva tu hora")
        self.assertContains(page, "Sube tu orden médica")
        self.assertNotContains(page, "Te visitamos en tu casa")
        self.client.post(reverse("start_manual"))
        order = Order.objects.get()
        details = self.client.get(reverse("order", args=[order.public_id]))
        self.assertNotContains(details, 'name="address"')
        self.assertContains(details, "Previsión")
        self.assertNotContains(details, "¿Qué servicios")
        self.assertContains(details, 'name="patient_name"')
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        response = self.client.post(reverse("order_details", args=[order.public_id]),
                                    {"coverage": fonasa.pk, "phone_country": "56", "contact_phone": "12345678",
                                     "patient_name": "Ana  Rojas"})
        self.assertRedirects(response, reverse("exams", args=[order.public_id]))
        self.assertContains(self.client.get(response["Location"]), "¿Qué servicios necesitas?")
        order.refresh_from_db()
        self.assertEqual(order.patient_name, "Ana Rojas")
        self.assertEqual(order.visit_fee_clp, 0)
        self.assertTrue(order.has_details)
        services.add_exam(order, Exam.objects.filter(lab=self.lab).first())
        exams = self.client.get(reverse("exams", args=[order.public_id]))
        self.assertContains(exams, "Revisa tus servicios")
        self.assertNotContains(exams, "Visita a domicilio")
        self.assertContains(exams, "En Av. Providencia 1234.")
        schedule = self.client.get(reverse("schedule", args=[order.public_id]))
        self.assertContains(schedule, "Reservar hora")
        self.assertNotContains(schedule, 'name="patient_name"')
        self.assertContains(schedule, 'name="patient_rut"')
        start = slots.available_slots(self.lab, exclude_order=order, order=order)[0].offers[0].start
        response = self.client.post(reverse("book", args=[order.public_id]),
                                    {"slot": start.isoformat(), "patient_rut": "11.111.111-1"})
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual((order.patient_name, order.patient_rut_valid), ("Ana Rojas", True))
        booked = self.client.get(reverse("schedule", args=[order.public_id]))
        self.assertContains(booked, "Hora reservada")
        self.assertContains(booked, "Te esperamos en <strong>Av. Providencia 1234</strong>")
        self.assertNotContains(booked, "Visita a domicilio")
        ics = self.client.get(reverse("calendar_event", args=[order.public_id])).content.decode()
        self.assertIn("LOCATION:Av. Providencia 1234", ics)

    def test_vet_with_one_price_list_skips_coverage_and_upload(self):
        Lab.objects.filter(pk=self.lab.pk).update(business=Lab.Business.VET)
        Coverage.objects.filter(lab=self.lab).exclude(kind="fonasa").update(active=False)
        page = self.client.get(reverse("start"))
        self.assertContains(page, "Comenzar")
        self.assertNotContains(page, 'type="file"')
        self.client.post(reverse("start_manual"))
        order = Order.objects.get()
        details = self.client.get(reverse("order", args=[order.public_id]))
        self.assertNotContains(details, 'name="coverage"')
        self.assertContains(details, "Tus datos")
        response = self.client.post(reverse("order_details", args=[order.public_id]),
                                    {"phone_country": "56", "contact_phone": "12345678", "patient_name": "Luna"})
        self.assertRedirects(response, reverse("exams", args=[order.public_id]))
        order.refresh_from_db()
        self.assertEqual(order.coverage.kind, "fonasa")


class IncludedVisitTests(TestCase):
    def test_free_home_visit_reads_included(self):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        lab = Lab.objects.get(slug="biodata")
        Lab.objects.filter(pk=lab.pk).update(visit_base_fee_clp=0, visit_fee_per_km_clp=0)
        self.client.post(reverse("start_manual"))
        order = Order.objects.get()
        Order.objects.filter(pk=order.pk).update(coverage=Coverage.objects.filter(lab=lab).first(), visit_fee_clp=0,
                                                 address="Av. Irarrázaval 3000", latitude=-33.45, longitude=-70.6)
        services.add_exam(order, Exam.objects.filter(lab=lab).first())
        exams = self.client.get(reverse("exams", args=[order.public_id]))
        self.assertContains(exams, "Incluida")
        self.assertNotContains(exams, " km)")


class ServiceDurationTests(TestCase):
    """At the center a booking takes its services' length, and start times follow the lab's spacing."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")
        Lab.objects.filter(pk=cls.lab.pk).update(home_visits=False, business=Lab.Business.PHYSIO, slot_minutes=30,
                                                 service_base_min=0, min_notice_hours=0)
        cls.lab.refresh_from_db()
        cls.exam = Exam.objects.filter(lab=cls.lab).first()
        Exam.objects.filter(pk=cls.exam.pk).update(duration_min=90)

    def order(self):
        order = Order.objects.create(lab=self.lab, status=Order.Status.READY, contact_phone="+56911112222",
                                     coverage=Coverage.objects.filter(lab=self.lab).first(), visit_fee_clp=0)
        services.add_exam(order, Exam.objects.get(pk=self.exam.pk))
        return order

    def test_long_booking_blocks_the_following_starts(self):
        from routing.service import estimate_minutes
        first = self.order()
        self.assertEqual(estimate_minutes(first), 90)
        day = slots.available_slots(self.lab, order=first)[1]
        starts = day.slots
        self.assertEqual((starts[1] - starts[0]).seconds, 30 * 60)
        self.assertEqual((day.offers[0].end - day.offers[0].start).seconds, 90 * 60)
        self.assertTrue(slots.book(first, starts[0]))
        second = self.order()
        again = next(d for d in slots.available_slots(self.lab, order=second) if d.date == day.date).slots
        self.assertNotIn(starts[1], again)
        self.assertNotIn(starts[2], again)
        self.assertIn(starts[3], again)
        self.assertIn(", de ", slots.order_slot_label(first))
        ics = visit_ics(first, services.merge_prep([self.exam]))
        self.assertIn("DTEND", ics)

    def test_lab_exams_without_duration_keep_tube_timing(self):
        Exam.objects.filter(pk=self.exam.pk).update(duration_min=None)
        Lab.objects.filter(pk=self.lab.pk).update(service_base_min=10)
        self.lab.refresh_from_db()
        from routing.service import estimate_minutes
        order = self.order()
        self.assertGreaterEqual(estimate_minutes(order), 10)
        self.assertLess(estimate_minutes(order), 30)


@override_settings(LAB_HOST_SUFFIXES=[".lab.compile.cl", ".localhost"], ALLOWED_HOSTS=["*"])
class CarWashTests(TestCase):
    """A business page with prices by vehicle size, and booking without health or RUT questions."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", "--slug", "demo", "--name", "Demo", stdout=open("/dev/null", "w"))
        call_command("clone_lab", "lavado", "--name", "Lavado", "--color", "#0aa3dc", "--lat", "-33.41",
                     "--lng", "-70.58", "--business", "carwash", "--catalog", "carwash", "--hours", "0-5=09:00-19:00",
                     stdout=open("/dev/null", "w"))
        Lab.objects.filter(slug="lavado").update(show_landing=True, headline="Lavado ecológico a domicilio",
                                                 service_area="Las Condes y Vitacura", min_notice_hours=0,
                                                 faq="¿Usan agua?\nNo, es un lavado en seco.")
        cls.lab = Lab.objects.get(slug="lavado")

    def test_service_menu_is_ticked_in_place(self):
        self.post(reverse("start_manual"))
        order = Order.objects.get(lab=self.lab)
        mediano = Coverage.objects.get(lab=self.lab, name="Mediano")
        Order.objects.filter(pk=order.pk).update(coverage=mediano, address="Apoquindo 1", visit_fee_clp=0)
        page = self.get(reverse("exams", args=[order.public_id]))
        self.assertContains(page, "¿Qué servicios necesitas?")
        self.assertContains(page, "Tapicería")
        self.assertContains(page, 'aria-pressed="false"', count=Exam.objects.filter(lab=self.lab, active=True).count())
        self.assertNotContains(page, "data-search")
        simple = Exam.objects.get(lab=self.lab, name="Combo Full Simple")
        added = self.post(reverse("add_exam", args=[order.public_id, simple.pk]))
        self.assertContains(added, 'aria-pressed="true"', count=1)
        removed = self.post(reverse("toggle_line", args=[order.public_id, order.lines.get().pk]))
        self.assertNotContains(removed, 'aria-pressed="true"')
        with mock.patch("orders.views.SERVICE_MENU_MAX", 3):
            self.assertContains(self.get(reverse("exams", args=[order.public_id])), "data-search")

    def get(self, url):
        return self.client.get(url, HTTP_HOST="lavado.localhost")

    def post(self, url, data=None):
        return self.client.post(url, data or {}, HTTP_HOST="lavado.localhost")

    def test_business_page_and_booking(self):
        page = self.get("/")
        self.assertContains(page, "Lavado ecológico a domicilio")
        self.assertContains(page, "Combo Full Simple")
        self.assertContains(page, "$22.990")
        self.assertContains(page, "SUV o station wagon")
        self.assertContains(page, "¿Usan agua?")
        self.assertContains(self.get(reverse("booking_start")), "Comenzar")
        silver = Exam.objects.get(lab=self.lab, name="Combo Full Silver")
        response = self.post(reverse("start_manual"), {"service": silver.pk})
        order = Order.objects.get(lab=self.lab)
        self.assertEqual(list(order.selected_exams()), [silver])
        details = self.get(response["Location"])
        self.assertContains(details, "¿De qué tamaño es tu vehículo?")
        self.assertContains(details, "¿Dónde está el vehículo?")
        self.assertContains(details, "Grande · SUV o station wagon")
        self.assertNotContains(details, "sistema previsional de salud")
        self.assertNotContains(details, "Combo Full Silver")
        grande = Coverage.objects.get(lab=self.lab, name="Grande")
        self.post(reverse("order_details", args=[order.public_id]), {
            "coverage": grande.pk, "address": "Av. Apoquindo 4000, Las Condes", "latitude": "-33.415",
            "longitude": "-70.59", "phone_country": "56", "contact_phone": "12345678", "patient_name": "Ana"})
        order.refresh_from_db()
        self.assertEqual(order.visit_fee_clp, 0)
        exams = self.get(reverse("exams", args=[order.public_id]))
        self.assertContains(exams, "$28.990")
        self.assertContains(exams, "Vehículo grande.")
        schedule = self.get(reverse("schedule", args=[order.public_id]))
        self.assertNotContains(schedule, 'name="patient_rut"')
        self.assertNotContains(schedule, 'name="patient_name"')
        start = slots.available_slots(self.lab, exclude_order=order, order=order)[0].offers[0].start
        response = self.post(reverse("book", args=[order.public_id]), {"slot": start.isoformat()})
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertTrue(order.is_booked)
        self.assertEqual(order.service_minutes, 80)


class ClosureTests(TestCase):
    """Public holidays and the business's own blocks take their hours out of the offer."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")
        Lab.objects.filter(pk=cls.lab.pk).update(min_notice_hours=0, booking_days_ahead=7)
        OpeningHours.objects.filter(lab=cls.lab).delete()
        OpeningHours.objects.bulk_create(OpeningHours(lab=cls.lab, weekday=d, opens=time(9), closes=time(14))
                                         for d in range(7))

    def now(self):
        return timezone.make_aware(datetime(2026, 12, 21, 6, 0))

    def days(self, **kwargs):
        lab = Lab.objects.get(pk=self.lab.pk)
        return {d.date: [timezone.localtime(s).hour for s in d.slots] for d in slots.available_slots(lab, now=self.now(), **kwargs)}

    def test_holidays_are_closed_unless_the_lab_opens(self):
        self.assertNotIn(date(2026, 12, 25), self.days())
        self.assertIn(date(2026, 12, 24), self.days())
        Lab.objects.filter(pk=self.lab.pk).update(open_on_holidays=True)
        self.assertIn(date(2026, 12, 25), self.days())

    def test_blocks_close_a_day_or_some_hours(self):
        from labs.models import ScheduleBlock
        ScheduleBlock.objects.create(lab=self.lab, date=date(2026, 12, 22))
        ScheduleBlock.objects.create(lab=self.lab, date=date(2026, 12, 23), starts=time(10), ends=time(12))
        days = self.days()
        self.assertNotIn(date(2026, 12, 22), days)
        self.assertEqual(days[date(2026, 12, 23)], [9, 12, 13])

    def test_center_bookings_cannot_run_into_a_block(self):
        from labs.models import ScheduleBlock
        Lab.objects.filter(pk=self.lab.pk).update(home_visits=False, slot_minutes=30, service_base_min=90)
        ScheduleBlock.objects.create(lab=self.lab, date=date(2026, 12, 23), starts=time(11), ends=time(12))
        lab = Lab.objects.get(pk=self.lab.pk)
        order = Order.objects.create(lab=lab, status=Order.Status.READY, visit_fee_clp=0,
                                     coverage=Coverage.objects.filter(lab=lab).first())
        day = next(d for d in slots.available_slots(lab, now=self.now(), order=order) if d.date == date(2026, 12, 23))
        starts = [timezone.localtime(s).strftime("%H:%M") for s in day.slots]
        self.assertEqual(starts, ["09:00", "09:30", "12:00", "12:30"])


class DepositAndConfirmationTests(TestCase):
    """Deposits through the demo payment, and the patient confirming attendance on the web."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")
        Lab.objects.filter(pk=cls.lab.pk).update(deposit_percent=30, deposit_min_clp=5000, deposit_required=True)

    def booked(self, days_ahead=1):
        lab = Lab.objects.get(pk=self.lab.pk)
        order = Order.objects.create(lab=lab, status=Order.Status.READY, contact_phone="+56911112222",
                                     coverage=Coverage.objects.get(lab=lab, kind="fonasa"), visit_fee_clp=20000,
                                     address="Plaza de Armas 444", latitude=-33.43, longitude=-70.65,
                                     patient_name="Ana Rojas", patient_rut="11.111.111-1", patient_rut_valid=True,
                                     slot_start=timezone.now() + timedelta(days=days_ahead), booked_at=timezone.now())
        services.add_exam(order, Exam.objects.get(lab=lab, name="Hemograma"))
        return order

    def test_deposit_required_until_paid(self):
        order = self.booked()
        self.assertTrue(order.awaiting_deposit)
        self.assertFalse(order.can_confirm)
        url = reverse("schedule", args=[order.public_id])
        page = self.client.get(url)
        self.assertContains(page, "queda por confirmar hasta que pagues el abono")
        self.assertNotContains(page, "Confirmar asistencia")
        total = page.context["quote"].total_clp
        deposit = page.context["deposit_clp"]
        self.assertEqual(deposit, max(5000, round(total * 0.3, -2)))
        self.client.post(reverse("pay", args=[order.public_id]), {"method": "card", "amount": "deposit"})
        order.refresh_from_db()
        self.assertEqual((order.paid_clp, order.paid_deposit), (deposit, True))
        self.assertFalse(order.awaiting_deposit)
        page = self.client.get(url)
        self.assertContains(page, "Abono recibido")
        self.assertContains(page, "Queda un saldo de")
        self.assertContains(page, "Confirmar asistencia")
        self.client.post(reverse("confirm_attendance", args=[order.public_id]))
        order.refresh_from_db()
        self.assertIsNotNone(order.patient_confirmed_at)
        self.assertEqual(order.visit_status, Order.Visit.CONFIRMED)
        self.assertContains(self.client.get(url), "Confirmaste tu asistencia")

    def test_total_payment_and_confirmation_window(self):
        Lab.objects.filter(pk=self.lab.pk).update(deposit_required=False)
        far = self.booked(days_ahead=5)
        self.assertFalse(far.can_confirm)
        self.client.post(reverse("confirm_attendance", args=[far.public_id]))
        far.refresh_from_db()
        self.assertIsNone(far.patient_confirmed_at)
        Lab.objects.filter(pk=self.lab.pk).update(show_online_payment=True)
        near = self.booked()
        self.client.post(reverse("pay", args=[near.public_id]), {"method": "transfer", "amount": "total"})
        near.refresh_from_db()
        self.assertFalse(near.paid_deposit)
        self.assertTrue(near.can_confirm)


class PricesWhileChoosingTests(TestCase):
    """Services show a price from step 2 on: the lowest across rates until one is chosen."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")

    def manual_order(self):
        self.client.post(reverse("start_manual"))
        return Order.objects.get()

    def test_from_prices_then_the_chosen_rate(self):
        order = self.manual_order()
        page = self.client.get(reverse("order", args=[order.public_id]))
        self.assertContains(page, "Todavía no eliges exámenes. Búscalos aquí abajo.")
        hemo = Exam.objects.get(lab=self.lab, name="Hemograma")
        rates = list(Coverage.objects.filter(lab=self.lab, active=True))
        lowest = min(a for a in (services.build_quote([hemo], c).lines[0].amount_clp for c in rates) if a is not None)
        results = self.client.get(reverse("search_exams", args=[order.public_id]), {"q": "hemograma"})
        self.assertContains(results, "<small>Desde</small>")
        self.assertContains(results, clp(lowest))
        self.client.post(reverse("add_exam", args=[order.public_id, hemo.pk]), HTTP_HX_REQUEST="true")
        page = self.client.get(reverse("order", args=[order.public_id]))
        self.assertContains(page, f"<small>Desde</small> {clp(lowest)}")
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        saved = self.client.post(reverse("order_details", args=[order.public_id]), {"coverage": fonasa.pk},
                                 HTTP_HX_REQUEST="true")
        self.assertContains(saved, 'id="lines" hx-swap-oob="outerHTML"')
        self.assertContains(saved, clp(services.build_quote([hemo], fonasa).lines[0].amount_clp))
        self.assertNotContains(saved, "Desde")

    def test_single_rate_shows_exact_prices(self):
        Coverage.objects.filter(lab=self.lab).exclude(kind="fonasa").update(active=False)
        order = self.manual_order()
        hemo = Exam.objects.get(lab=self.lab, name="Hemograma")
        services.add_exam(order, hemo)
        page = self.client.get(reverse("order", args=[order.public_id]))
        price = services.build_quote([hemo], Coverage.objects.get(lab=self.lab, kind="fonasa")).lines[0].amount_clp
        self.assertContains(page, clp(price))
        self.assertNotContains(page, "<small>Desde</small>")


class DisplayPriceTests(TestCase):
    def test_same_price_on_every_rate_is_not_a_from_price(self):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        lab = Lab.objects.get(slug="biodata")
        exam = Exam.objects.get(lab=lab, name="Hemograma")
        private = list(Coverage.objects.filter(lab=lab).exclude(kind="fonasa"))
        Coverage.objects.filter(lab=lab, kind="fonasa").update(active=False)
        for rate in private:
            Price.objects.update_or_create(exam=exam, coverage=rate, defaults={"amount_clp": 7000})
        if len(private) == 1:
            other = Coverage.objects.create(lab=lab, name="Otra", kind="private")
            Price.objects.create(exam=exam, coverage=other, amount_clp=7000)
        self.assertEqual(services.display_prices(Lab.objects.get(pk=lab.pk), None, [exam])[exam.id], (7000, False))
