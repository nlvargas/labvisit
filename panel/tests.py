from datetime import timedelta

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalog.models import Coverage, Exam, Price
from labs.models import Lab, LabMember
from orders import services, slots
from orders.models import Order


class PanelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")
        cls.other_lab = Lab.objects.create(name="Otro", slug="otro")
        cls.staff = User.objects.create_user("secretaria", password="x")
        LabMember.objects.create(lab=cls.lab, user=cls.staff)
        cls.outsider = User.objects.create_user("otro", password="x")
        LabMember.objects.create(lab=cls.other_lab, user=cls.outsider)

    def booked_order(self):
        order = Order.objects.create(
            lab=self.lab, status=Order.Status.READY, patient_name="Ana Pérez", contact_phone="+56911112222",
            coverage=Coverage.objects.get(lab=self.lab, kind="fonasa"), address="Plaza de Armas 444",
            latitude=-33.4378, longitude=-70.6505, distance_km=2.3, visit_fee_clp=19500,
        )
        services.add_exam(order, Exam.objects.get(lab=self.lab, name="Hemograma"))
        start = slots.available_slots(self.lab)[0].slots[0]
        self.assertTrue(slots.book(order, start))
        return order

    def test_requires_lab_staff(self):
        self.assertRedirects(self.client.get(reverse("panel_agenda")),
                             reverse("login") + "?next=" + reverse("panel_agenda"))
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(reverse("panel_agenda")).status_code, 403)
        order = self.booked_order()
        self.assertEqual(self.client.get(reverse("panel_order", args=[order.public_id])).status_code, 403)

    def test_agenda_and_actions(self):
        order = self.booked_order()
        unbooked = Order.objects.create(lab=self.lab, coverage=order.coverage, address="Los Leones 10",
                                        visit_fee_clp=18000, contact_phone="+56933334444")
        self.client.force_login(self.staff)
        week = timezone.localdate(order.slot_start).isoformat()
        response = self.client.get(reverse("panel_agenda") + f"?week={week}")
        self.assertContains(response, "Ana Pérez")
        self.assertContains(response, "Por confirmar")
        self.assertContains(response, "1 visita por confirmar")
        self.assertContains(response, "+56933334444")
        self.assertContains(response, reverse("panel_order", args=[unbooked.public_id]))

        detail = self.client.get(reverse("panel_order", args=[order.public_id]))
        self.assertContains(detail, "Hemograma")
        self.assertContains(detail, "https://wa.me/56911112222")
        self.assertContains(detail, "Confirmar visita")

        url = lambda action: reverse("panel_order_action", args=[order.public_id, action])
        self.client.post(url("confirm"))
        order.refresh_from_db()
        self.assertEqual(order.visit_status, Order.Visit.CONFIRMED)
        self.client.post(url("notes"), {"staff_notes": "Llamar antes"})
        order.refresh_from_db()
        self.assertEqual(order.staff_notes, "Llamar antes")

        self.client.post(url("cancel"))
        order.refresh_from_db()
        self.assertEqual(order.visit_status, Order.Visit.CANCELLED)
        free = {s for day in slots.available_slots(self.lab) for s in day.slots}
        self.assertIn(order.slot_start, free)
        self.assertEqual(self.client.post(url("explode")).status_code, 404)

    def test_week_navigation(self):
        self.client.force_login(self.staff)
        next_monday = timezone.localdate() + timedelta(days=7 - timezone.localdate().weekday())
        response = self.client.get(reverse("panel_agenda") + f"?week={next_monday.isoformat()}")
        self.assertContains(response, "Hoy</a>")


class MetricsAndNurseTests(TestCase):
    setUpTestData = classmethod(PanelTests.setUpTestData.__func__)
    booked_order = PanelTests.booked_order

    def nurse(self):
        from labs.models import Nurse, NurseSchedule
        nurse = Nurse.objects.create(lab=self.lab, name="Carla Muñoz")
        for weekday in range(7):
            NurseSchedule.objects.create(nurse=nurse, weekday=weekday, starts="07:00", ends="20:00")
        return nurse

    def test_metrics_page(self):
        order = self.booked_order()
        self.client.force_login(self.staff)
        week = timezone.localdate(order.slot_start).isoformat()
        response = self.client.get(reverse("panel_metrics") + f"?week={week}")
        self.assertContains(response, "visitas por profesional al día")
        self.assertContains(response, "de agendamiento manual ahorradas")

    def test_nurse_link_and_actions(self):
        nurse = self.nurse()
        order = self.booked_order()
        token = nurse.route_token()
        day = timezone.localdate(order.slot_start).isoformat()
        self.assertEqual(self.client.get(reverse("nurse_route", args=["wrong"])).status_code, 404)
        page = self.client.get(reverse("nurse_route", args=[token]) + f"?day={day}")
        self.assertContains(page, "Ana Pérez")
        self.assertContains(page, "Voy en camino")

        on_the_way = self.client.post(reverse("nurse_action", args=[token, order.public_id, "en-route"]))
        self.assertTrue(on_the_way["Location"].startswith("https://wa.me/56911112222?text="))
        self.client.post(reverse("nurse_action", args=[token, order.public_id, "arrived"]))
        self.client.post(reverse("nurse_action", args=[token, order.public_id, "done"]))
        order.refresh_from_db()
        self.assertIsNotNone(order.en_route_at)
        self.assertIsNotNone(order.arrived_at)
        self.assertEqual(order.visit_status, Order.Visit.COMPLETED)
        self.assertContains(self.client.get(reverse("nurse_route", args=[token]) + f"?day={day}"), "Lista a las")

    def test_payment_button_only_when_enabled(self):
        order = self.booked_order()
        url = reverse("schedule", args=[order.public_id])
        self.assertNotContains(self.client.get(url), "Paga en línea")
        self.assertEqual(self.client.post(reverse("pay", args=[order.public_id]), {"method": "card"}).status_code, 404)
        Lab.objects.filter(pk=self.lab.pk).update(show_online_payment=True)
        page = self.client.get(url)
        self.assertContains(page, "Paga en línea")
        self.assertContains(page, "img/pay/webpay.png")
        self.client.post(reverse("pay", args=[order.public_id]), {"method": "bitcoin"})
        order.refresh_from_db()
        self.assertIsNone(order.paid_at)
        response = self.client.post(reverse("pay", args=[order.public_id]), {"method": "mercadopago"})
        self.assertRedirects(response, url + "#payment", fetch_redirect_response=False)
        order.refresh_from_db()
        self.assertEqual(order.payment_method, "mercadopago")
        self.assertGreater(order.paid_clp, 0)
        paid = self.client.get(url)
        self.assertContains(paid, "Pago recibido")
        self.assertNotContains(paid, "data-pay>")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("panel_order", args=[order.public_id])), "Pagada en línea")
        week = timezone.localdate(order.slot_start).isoformat()
        self.assertContains(self.client.get(reverse("panel_agenda") + f"?week={week}"), "Pagada")


class FunnelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")

    def test_one_funnel_per_channel(self):
        from django.utils import timezone
        from panel.metrics import funnel
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        now = timezone.now()
        details = {"coverage": fonasa, "address": "x", "visit_fee_clp": 1000}
        Order.objects.create(lab=self.lab, channel=Order.Channel.WHATSAPP)
        Order.objects.create(lab=self.lab, channel=Order.Channel.WHATSAPP, **details)
        Order.objects.create(lab=self.lab, channel=Order.Channel.WHATSAPP, schedule_seen_at=now,
                             nudge_sent_at=now - timedelta(minutes=5), booked_at=now, slot_start=now, **details)
        Order.objects.create(lab=self.lab, **details)
        today = timezone.localdate()
        wa = funnel(self.lab, today, today, Order.Channel.WHATSAPP)
        self.assertEqual([s["count"] for s in wa["steps"]], [3, 2, 1, 1])
        self.assertEqual(wa["steps"][1]["lost"], 1)
        self.assertEqual((wa["nudged"], wa["nudged_booked"]), (1, 1))
        web = funnel(self.lab, today, today, Order.Channel.WEB)
        self.assertEqual([s["count"] for s in web["steps"]], [1, 1, 0, 0])


class PriceListTests(TestCase):
    setUpTestData = classmethod(PanelTests.setUpTestData.__func__)

    def test_edit_in_the_panel(self):
        self.assertEqual(self.client.get(reverse("panel_prices")).status_code, 302)
        self.client.force_login(self.staff)
        page = self.client.get(reverse("panel_prices"))
        self.assertContains(page, "Precios y servicios")
        hemo = Exam.objects.get(lab=self.lab, name="Hemograma")
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        data = {}
        for exam in Exam.objects.filter(lab=self.lab):
            data[f"name-{exam.pk}"] = exam.name
            data[f"active-{exam.pk}"] = "on"
            for price in exam.prices.all():
                data[f"price-{exam.pk}-{price.coverage_id}"] = str(price.amount_clp)
        data[f"price-{hemo.pk}-{fonasa.pk}"] = "4.990"
        data[f"duration-{hemo.pk}"] = "15"
        data["name-new"], data[f"price-new-{fonasa.pk}"], data["duration-new"] = "Perfil express", "9990", "20"
        response = self.client.post(reverse("panel_prices"), data)
        self.assertRedirects(response, reverse("panel_prices"))
        hemo.refresh_from_db()
        self.assertEqual(hemo.duration_min, 15)
        self.assertEqual(Price.objects.get(exam=hemo, coverage=fonasa).amount_clp, 4990)
        new = Exam.objects.get(lab=self.lab, name="Perfil express")
        self.assertEqual((new.duration_min, new.prices.get(coverage=fonasa).amount_clp), (20, 9990))
        data[f"duration-{hemo.pk}"] = "quince"
        self.client.post(reverse("panel_prices"), {**data, "name-new": ""})
        hemo.refresh_from_db()
        self.assertEqual(hemo.duration_min, 15)

    def test_excel_round_trip(self):
        import io
        from openpyxl import load_workbook
        self.client.force_login(self.staff)
        response = self.client.get(reverse("panel_prices_export"))
        self.assertEqual(response["Content-Type"],
                         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        book = load_workbook(io.BytesIO(response.content))
        sheet = book["Precios"]
        header = [c.value for c in sheet[1]]
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        name_col, price_col = header.index("Servicio"), header.index(f"Precio {fonasa.name}")
        duration_col, active_col = header.index("Duración (min)"), header.index("Activo")
        for row in sheet.iter_rows(min_row=2):
            if row[name_col].value == "Hemograma":
                row[price_col].value, row[duration_col].value = "$5.500", 12
        sheet.append(["Lavado premium", "Lavados", "Con cera", 90] + [None] * (len(header) - 4))
        sheet.cell(sheet.max_row, price_col + 1).value = 25000
        sheet.append(["Malo", "", "", "mucho"] + [None] * (len(header) - 4))
        sheet.cell(1, len(header) + 1).value = "Comentario"
        out = io.BytesIO()
        book.save(out)
        upload = SimpleUploadedFile("precios.xlsx", out.getvalue())
        page = self.client.post(reverse("panel_prices_import"), {"file": upload}, follow=True)
        self.assertContains(page, "nuevos")
        self.assertContains(page, "Fila")
        self.assertContains(page, "Comentario")
        hemo = Exam.objects.get(lab=self.lab, name="Hemograma")
        self.assertEqual((hemo.duration_min, hemo.prices.get(coverage=fonasa).amount_clp), (12, 5500))
        premium = Exam.objects.get(lab=self.lab, name="Lavado premium")
        self.assertEqual((premium.category, premium.duration_min), ("Lavados", 90))
        self.assertFalse(Exam.objects.filter(lab=self.lab, name="Malo").exists())

    def test_rejects_files_that_are_not_excel(self):
        self.client.force_login(self.staff)
        page = self.client.post(reverse("panel_prices_import"),
                                {"file": SimpleUploadedFile("precios.xlsx", b"hola")}, follow=True)
        self.assertContains(page, "No pudimos leer el archivo")


class BlockPanelTests(TestCase):
    setUpTestData = classmethod(PanelTests.setUpTestData.__func__)
    booked_order = PanelTests.booked_order

    def test_add_list_and_remove_blocks(self):
        from labs.models import ScheduleBlock
        order = self.booked_order()
        self.client.force_login(self.staff)
        day = timezone.localdate(order.slot_start)
        page = self.client.post(reverse("panel_blocks"), {"date": day.isoformat(), "whole_day": "on",
                                                          "reason": "Vacaciones"}, follow=True)
        self.assertContains(page, "no se cancelaron")
        self.assertContains(page, "Vacaciones")
        order.refresh_from_db()
        self.assertTrue(order.is_booked)
        block = ScheduleBlock.objects.get(lab=self.lab)
        self.assertNotIn(day, [d.date for d in slots.available_slots(self.lab)])
        bad = self.client.post(reverse("panel_blocks"), {"date": day.isoformat(), "starts": "12:00", "ends": "10:00"},
                               follow=True)
        self.assertContains(bad, "Indica desde y hasta")
        self.client.post(reverse("panel_delete_block", args=[block.pk]))
        self.assertFalse(ScheduleBlock.objects.exists())
        self.assertContains(self.client.get(reverse("panel_blocks")), "Feriados")


class ReviewPanelTests(TestCase):
    setUpTestData = classmethod(PanelTests.setUpTestData.__func__)
    booked_order = PanelTests.booked_order

    def test_completing_stamps_the_time_and_ratings_show(self):
        order = self.booked_order()
        self.client.force_login(self.staff)
        self.client.post(reverse("panel_order_action", args=[order.public_id, "complete"]))
        order.refresh_from_db()
        self.assertIsNotNone(order.completed_at)
        Order.objects.filter(pk=order.pk).update(review_rating=2, review_comment="Llegaron tarde",
                                                 reviewed_at=timezone.now())
        page = self.client.get(reverse("panel_order", args=[order.public_id]))
        self.assertContains(page, "Nota 2 de 5")
        self.assertContains(page, "Llegaron tarde")
        week = timezone.localdate().isoformat()
        metrics = self.client.get(reverse("panel_metrics") + f"?week={week}")
        self.assertContains(metrics, "Opiniones")
        self.assertContains(metrics, "«Llegaron tarde»")
