import hashlib
import hmac
import json
import shutil
import tempfile
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from catalog.models import Coverage
from labs.geo import Place
from labs.models import Lab
from orders import slots
from orders.models import Order

from .client import ConsoleClient
from .flow import handle_incoming
from .inbound import Incoming, parse_webhook
from .models import Conversation

MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA, READER_PROVIDER="fake", JOBS_BACKEND="sync", LAB_URL_TEMPLATE="https://{slug}.lab.test")
class FlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.client_wa = ConsoleClient(output=lambda *_: None)
        self.count = 0

    def send(self, kind, **fields):
        self.count += 1
        incoming = Incoming(phone_number_id="", phone="56911112222", wa_id=f"m{self.count}", kind=kind, **fields)
        before = len(self.client_wa.sent)
        handle_incoming(incoming, client=self.client_wa, lab=self.lab)
        return self.client_wa.sent[before:]

    def conversation(self):
        return Conversation.objects.get(lab=self.lab, phone="56911112222")

    def test_full_booking_with_order_photo(self):
        greeting = self.send("text", text="hola")
        self.assertIn("foto o PDF", greeting[0]["body"])

        self.client_wa.media["img1"] = (b"fake-image", "image/jpeg")
        replies = self.send("image", media_id="img1", mime_type="image/jpeg")
        review = replies[-1]
        self.assertEqual(review["kind"], "buttons")
        self.assertIn("1. Hemograma", review["body"])
        self.assertIn("«Gl...ina»", review["body"])

        replies = self.send("text", text="quitar 1")
        self.assertNotIn("Hemograma", replies[-1]["body"])
        replies = self.send("text", text="vitamina b12")
        self.assertIn("Vitamina B12", replies[-1]["body"])

        replies = self.send("reply", reply_id="exams_ok")
        self.assertEqual(replies[-1]["kind"], "buttons")
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        replies = self.send("reply", reply_id=f"cov_{fonasa.pk}")
        self.assertEqual(replies[-1]["kind"], "location_request")

        self.send("location", latitude=-33.4378, longitude=-70.6505)
        replies = self.send("text", text="Plaza de Armas 444, depto 1203")
        quote, days = replies[-2]["body"], replies[-1]
        self.assertIn("Vitamina B12", quote)
        self.assertNotIn("Hemograma", quote)
        self.assertIn("Visita a domicilio (2,3 km): $19.500", quote)
        self.assertIn("Ayuno de 12 horas", quote)
        self.assertEqual(days["kind"], "list")
        self.assertEqual(self.conversation().state, Conversation.State.AWAIT_DAY)
        self.assertIsNotNone(self.conversation().order.schedule_seen_at)

        replies = self.send("reply", reply_id=days["rows"][0][0])
        hours = replies[-1]
        self.assertEqual(hours["kind"], "list")
        self.assertEqual(hours["rows"][-1][0], "other_day")
        replies = self.send("reply", reply_id=hours["rows"][0][0])
        done = replies[-1]["body"]
        self.assertIn("tu visita quedó reservada", done)
        self.assertIn("https://biodata.lab.test/order/", done)

        order = self.conversation().order
        self.assertEqual(order.channel, Order.Channel.WHATSAPP)
        self.assertEqual(order.contact_phone, "56911112222")
        self.assertEqual(order.address, "Plaza de Armas 444, depto 1203")
        self.assertTrue(order.has_details)
        self.assertTrue(order.is_booked)
        self.assertEqual(self.conversation().state, Conversation.State.DONE)

    def test_greeting_in_progress_conversation_greets_again(self):
        self.send("text", text="hola")
        replies = self.send("text", text="Hola!")
        self.assertIn("foto o PDF", replies[-1]["body"])
        replies = self.send("text", text="buenas tardes")
        self.assertIn("foto o PDF", replies[-1]["body"])
        replies = self.send("text", text="quiero agendar algo raro")
        self.assertIn("No reconocí exámenes", replies[-1]["body"])
        self.assertIsNone(self.conversation().order)

    def test_typed_exams_without_order(self):
        self.send("text", text="hola")
        self.send("reply", reply_id="no_order")
        replies = self.send("text", text="hemograma, glicemia, cariotipo")
        body = replies[-1]["body"]
        self.assertIn("1. Hemograma\n2. Glicemia", body)
        self.assertIn("«cariotipo»", body)

    def test_out_of_range_location(self):
        self.send("text", text="hola")
        self.send("text", text="hemograma")
        self.send("reply", reply_id="exams_ok")
        coverage = Coverage.objects.get(lab=self.lab, kind="fonasa")
        self.send("reply", reply_id=f"cov_{coverage.pk}")
        replies = self.send("location", latitude=-34.17, longitude=-70.74)
        self.assertIn("no llegamos", replies[-1]["body"])

    def to_location_step(self):
        self.send("text", text="hola")
        self.send("text", text="hemograma")
        self.send("reply", reply_id="exams_ok")
        coverage = Coverage.objects.get(lab=self.lab, kind="fonasa")
        self.send("reply", reply_id=f"cov_{coverage.pk}")

    @override_settings(GOOGLE_MAPS_SERVER_KEY="test")
    def test_typed_address_is_found_and_confirmed(self):
        self.to_location_step()
        place = Place(-33.4378, -70.6505, "Plaza de Armas 444, Santiago, Chile", "pid1")
        with mock.patch("whatsapp.flow.geocode", return_value=place) as geocode:
            replies = self.send("text", text="Plaza de Armas 444 depto 1203, Santiago")
        geocode.assert_called_once()
        self.assertEqual(replies[-1]["kind"], "buttons")
        self.assertIn("Plaza de Armas 444, Santiago, Chile (2,3 km", replies[-1]["body"])
        self.assertEqual(self.conversation().state, Conversation.State.CONFIRM_ADDRESS)

        replies = self.send("reply", reply_id="address_ok")
        self.assertIn("Visita a domicilio (2,3 km): $19.500", replies[-2]["body"])
        self.assertEqual(replies[-1]["kind"], "list")
        order = self.conversation().order
        self.assertEqual(order.address, "Plaza de Armas 444 depto 1203, Santiago")
        self.assertEqual(order.address_place_id, "pid1")
        self.assertTrue(order.has_details)

    @override_settings(GOOGLE_MAPS_SERVER_KEY="test")
    def test_typed_address_retry_and_not_found(self):
        self.to_location_step()
        place = Place(-33.4378, -70.6505, "Otra calle 1, Santiago", "pid2")
        with mock.patch("whatsapp.flow.geocode", return_value=place):
            self.send("text", text="otra calle 1")
        replies = self.send("reply", reply_id="address_retry")
        self.assertIn("Escribe la dirección de nuevo", replies[-1]["body"])
        with mock.patch("whatsapp.flow.geocode", return_value=None):
            replies = self.send("text", text="asdf")
        self.assertIn("No encontré esa dirección", replies[-1]["body"])
        self.assertEqual(self.conversation().state, Conversation.State.AWAIT_LOCATION)

    @override_settings(GOOGLE_MAPS_SERVER_KEY="test")
    def test_typed_address_out_of_range(self):
        self.to_location_step()
        with mock.patch("whatsapp.flow.geocode", return_value=Place(-34.17, -70.74, "Rancagua", "pid3")):
            replies = self.send("text", text="Rancagua centro")
        self.assertIn("no llegamos", replies[-1]["body"])

    @override_settings(GOOGLE_MAPS_SERVER_KEY="")
    def test_typed_address_without_geocoding_uses_base_fee(self):
        self.to_location_step()
        replies = self.send("text", text="Los Leones 100, Providencia")
        self.assertIn("Visita a domicilio: $18.000", replies[-2]["body"])

    def test_clear_exams_ask_the_coverage_in_the_same_message(self):
        self.send("text", text="hola")
        replies = self.send("text", text="hemograma, glicemia")
        review = replies[-1]
        self.assertIn(review["kind"], ("buttons", "list"))
        self.assertIn("1. Hemograma\n2. Glicemia", review["body"])
        self.assertIn("previsión", review["body"])
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        ids = [row[0] for row in review.get("rows") or review["buttons"]]
        self.assertIn(f"cov_{fonasa.pk}", ids)
        self.assertEqual(ids[-1], "exams_edit")
        replies = self.send("reply", reply_id=f"cov_{fonasa.pk}")
        self.assertEqual(replies[-1]["kind"], "location_request")
        self.assertEqual(self.conversation().order.coverage, fonasa)

    def test_typing_the_coverage_on_the_review_sets_it(self):
        self.send("text", text="hola")
        self.send("text", text="hemograma")
        replies = self.send("text", text="Fonasa")
        self.assertEqual(replies[-1]["kind"], "location_request")
        self.assertEqual(self.conversation().order.coverage.kind, "fonasa")

    def prefilled_review(self):
        self.send("text", text="hola")
        self.send("text", text="hemograma")
        Order.objects.filter(pk=self.conversation().order_id).update(
            details_prefilled=True, coverage=Coverage.objects.get(lab=self.lab, kind="fonasa"),
            address="Plaza de Armas 444", apartment="depto 1203", address_notes="timbre 1203",
            latitude=-33.4378, longitude=-70.6505, distance_km=2.3, visit_fee_clp=19500)
        return self.send("text", text="quitar 9")

    def test_returning_patient_confirms_last_details_with_one_tap(self):
        review = self.prefilled_review()[-1]
        self.assertEqual(review["kind"], "buttons")
        self.assertIn("Previsión: Fonasa", review["body"])
        self.assertIn("Dirección: Plaza de Armas 444, depto 1203", review["body"])
        self.assertEqual([b[0] for b in review["buttons"]], ["prefill_ok", "exams_edit", "prefill_change"])
        replies = self.send("reply", reply_id="prefill_ok")
        self.assertIn("Visita en: Plaza de Armas 444, depto 1203", replies[-2]["body"])
        self.assertEqual(replies[-1]["kind"], "list")
        self.assertEqual(self.conversation().state, Conversation.State.AWAIT_DAY)

    def test_returning_patient_can_change_the_details(self):
        self.prefilled_review()
        replies = self.send("reply", reply_id="prefill_change")
        self.assertIn("previsional", replies[-1]["body"])
        order = self.conversation().order
        self.assertIsNone(order.coverage)
        self.assertEqual((order.address, order.apartment, order.address_notes), ("", "", ""))
        self.assertFalse(order.details_prefilled)

    @override_settings(GOOGLE_MAPS_SERVER_KEY="test")
    def test_new_address_drops_the_old_depto_and_notes(self):
        self.prefilled_review()
        self.send("reply", reply_id="prefill_change")
        self.send("reply", reply_id=f"cov_{Coverage.objects.get(lab=self.lab, kind='fonasa').pk}")
        with mock.patch("whatsapp.flow.geocode", return_value=Place(-33.4378, -70.6505, "Otra 1, Santiago", "p9")):
            self.send("text", text="Otra 1, Santiago")
        order = self.conversation().order
        self.assertEqual((order.apartment, order.address_notes), ("", ""))

    @override_settings(GOOGLE_MAPS_SERVER_KEY="test")
    def test_exact_address_skips_the_confirmation(self):
        self.to_location_step()
        place = Place(-33.4378, -70.6505, "Plaza de Armas 444, Santiago, Chile", "pid1", ("street_address",))
        with mock.patch("whatsapp.flow.geocode", return_value=place):
            replies = self.send("text", text="Plaza de Armas 444, Santiago")
        self.assertIn("Visita en: Plaza de Armas 444, Santiago, Chile", replies[-2]["body"])
        self.assertEqual(replies[-1]["kind"], "list")
        self.assertEqual(self.conversation().state, Conversation.State.AWAIT_DAY)
        replies = self.send("text", text="Cambiar dirección")
        self.assertIn("Escribe la dirección de nuevo", replies[-1]["body"])
        self.assertEqual(self.conversation().state, Conversation.State.AWAIT_LOCATION)

    def test_taken_slot_is_offered_again(self):
        self.to_location_step()
        self.send("location", latitude=-33.4378, longitude=-70.6505)
        replies = self.send("text", text="Plaza de Armas 444")
        replies = self.send("reply", reply_id=replies[-1]["rows"][0][0])
        slot_id = replies[-1]["rows"][0][0]
        other = Order.objects.create(lab=self.lab)
        self.assertTrue(slots.book(other, slots.parse_slot(slot_id.removeprefix("slot_"))))
        replies = self.send("reply", reply_id=slot_id)
        self.assertIn("ya no está disponible", replies[-2]["body"])
        self.assertEqual(replies[-1]["kind"], "list")
        self.assertEqual(self.conversation().state, Conversation.State.AWAIT_DAY)

    def test_restart_and_duplicates(self):
        self.send("text", text="hola")
        self.send("text", text="hemograma")
        self.assertEqual(self.conversation().state, Conversation.State.REVIEW_EXAMS)
        self.send("text", text="Reiniciar")
        self.assertEqual(self.conversation().state, Conversation.State.AWAIT_ORDER)
        incoming = Incoming(phone_number_id="", phone="56911112222", wa_id="dup", kind="text", text="glicemia")
        handle_incoming(incoming, client=self.client_wa, lab=self.lab)
        sent = len(self.client_wa.sent)
        handle_incoming(incoming, client=self.client_wa, lab=self.lab)
        self.assertEqual(len(self.client_wa.sent), sent)


WEBHOOK = {
    "object": "whatsapp_business_account",
    "entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": "PNID1"},
        "messages": [
            {"from": "56911112222", "id": "wamid.1", "type": "text", "text": {"body": "hola"}},
            {"from": "56911112222", "id": "wamid.2", "type": "location",
             "location": {"latitude": -33.4, "longitude": -70.6}},
            {"from": "56911112222", "id": "wamid.3", "type": "interactive",
             "interactive": {"type": "button_reply", "button_reply": {"id": "exams_ok", "title": "Sí"}}},
        ],
    }}]}],
}


@override_settings(WHATSAPP_APP_SECRET="secret", WHATSAPP_VERIFY_TOKEN="verify", JOBS_BACKEND="sync",
                   WHATSAPP_BACKEND="console")
class WebhookTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        Lab.objects.filter(slug="biodata").update(whatsapp_phone_number_id="PNID1")

    def test_parse(self):
        text, location, reply = parse_webhook(WEBHOOK)
        self.assertEqual((text.kind, text.text, text.phone_number_id), ("text", "hola", "PNID1"))
        self.assertEqual((location.latitude, location.longitude), (-33.4, -70.6))
        self.assertEqual((reply.kind, reply.reply_id), ("reply", "exams_ok"))

    def test_verify_challenge(self):
        url = reverse("whatsapp_webhook")
        ok = self.client.get(url, {"hub.mode": "subscribe", "hub.verify_token": "verify", "hub.challenge": "42"})
        self.assertEqual(ok.content, b"42")
        self.assertEqual(self.client.get(url, {"hub.mode": "subscribe", "hub.verify_token": "x"}).status_code, 403)

    def test_post_requires_signature(self):
        url = reverse("whatsapp_webhook")
        body = json.dumps(WEBHOOK).encode()
        self.assertEqual(self.client.post(url, body, content_type="application/json").status_code, 403)
        signature = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
        response = self.client.post(url, body, content_type="application/json", HTTP_X_HUB_SIGNATURE_256=signature)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Conversation.objects.filter(phone="56911112222", lab__slug="biodata").exists())

    def test_zappa_backend_gets_json_arguments(self):
        import sys
        import types

        calls = []

        def run(func, args=()):
            payload = json.loads(json.dumps(args))
            calls.append(func.__name__)
            func(*payload)

        fake = types.ModuleType("zappa.asynchronous")
        fake.run = run
        url = reverse("whatsapp_webhook")
        body = json.dumps(WEBHOOK).encode()
        signature = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
        with mock.patch.dict(sys.modules, {"zappa": types.ModuleType("zappa"), "zappa.asynchronous": fake}), \
                self.settings(JOBS_BACKEND="zappa"):
            response = self.client.post(url, body, content_type="application/json", HTTP_X_HUB_SIGNATURE_256=signature)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(calls, ["handle_incoming_data"] * 3)
        self.assertTrue(Conversation.objects.filter(phone="56911112222", lab__slug="biodata").exists())


class IsapreFlowTests(FlowTests):
    def test_isapre_asks_which_one(self):
        self.send("text", text="hola")
        self.send("text", text="hemograma")
        self.send("reply", reply_id="exams_ok")
        isapre = Coverage.objects.get(lab=self.lab, kind="isapre")
        replies = self.send("reply", reply_id=f"cov_{isapre.pk}")
        self.assertEqual(replies[-1]["kind"], "list")
        self.assertIn("Banmédica", [row[1] for row in replies[-1]["rows"]])
        replies = self.send("text", text="colmena")
        self.assertEqual(replies[-1]["kind"], "location_request")
        self.assertEqual(self.conversation().order.coverage_label, "Isapre Colmena")

    def test_typing_the_isapre_name_skips_the_list(self):
        self.send("text", text="hola")
        self.send("text", text="hemograma")
        self.send("reply", reply_id="exams_ok")
        replies = self.send("text", text="Isapre Consalud")
        self.assertEqual(replies[-1]["kind"], "location_request")
        self.assertEqual(self.conversation().order.isapre, "Consalud")


@override_settings(MEDIA_ROOT=MEDIA, READER_PROVIDER="fake", JOBS_BACKEND="sync", LAB_URL_TEMPLATE="https://{slug}.lab.test")
class LateDeliveryAndReminderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")

    def setUp(self):
        self.client_wa = ConsoleClient(output=lambda *_: None)
        self.count = 0

    def send(self, text="hola", sent_at=None):
        from django.utils import timezone
        self.count += 1
        stamp = int((sent_at or timezone.now()).timestamp())
        incoming = Incoming(phone_number_id="", phone="56911112222", wa_id=f"r{self.count}", kind="text", text=text,
                            raw={"timestamp": str(stamp), "type": "text", "text": {"body": text}})
        before = len(self.client_wa.sent)
        handle_incoming(incoming, client=self.client_wa, lab=self.lab)
        return self.client_wa.sent[before:]

    def at(self, hour, minute=0, day=19):
        from datetime import datetime
        from django.utils import timezone
        return timezone.make_aware(datetime(2026, 10, day, hour, minute))

    def quiet_conversation(self, inbound, outbound, state=Conversation.State.AWAIT_ORDER):
        from whatsapp.models import Conversation as C
        conversation = C.objects.create(lab=self.lab, phone="56933334444", state=state)
        C.objects.filter(pk=conversation.pk).update(last_inbound_at=inbound, last_outbound_at=outbound)
        return conversation

    def test_late_delivery_is_stored_but_not_answered(self):
        from datetime import timedelta
        from django.utils import timezone
        from whatsapp.models import Message
        self.assertEqual(self.send(sent_at=timezone.now() - timedelta(hours=2)), [])
        self.assertEqual(Message.objects.filter(direction="in").count(), 1)

    def test_older_message_than_one_already_handled_is_ignored(self):
        from datetime import timedelta
        from django.utils import timezone
        now = timezone.now()
        self.assertTrue(self.send(sent_at=now))
        self.assertEqual(self.send(sent_at=now - timedelta(minutes=3)), [])

    def test_one_reminder_after_an_hour_then_silence(self):
        from whatsapp.reminders import send_reminders
        conversation = self.quiet_conversation(self.at(10), self.at(10, 1))
        self.assertEqual(send_reminders(self.at(10, 30), client=self.client_wa), 0)
        self.assertEqual(send_reminders(self.at(11, 5), client=self.client_wa), 1)
        self.assertIn("¿Sigues ahí?", self.client_wa.sent[-1]["body"])
        self.assertEqual(send_reminders(self.at(12, 30), client=self.client_wa), 0)
        conversation.refresh_from_db()
        self.assertIsNotNone(conversation.reminder_sent_at)

    def test_reply_clears_the_reminder(self):
        from whatsapp.models import Conversation as C
        self.send()
        conversation = C.objects.get(phone="56911112222")
        C.objects.filter(pk=conversation.pk).update(reminder_sent_at=self.at(9))
        self.send("hola de nuevo")
        conversation.refresh_from_db()
        self.assertIsNone(conversation.reminder_sent_at)
        self.assertIsNotNone(conversation.last_outbound_at)
        self.assertGreaterEqual(conversation.last_outbound_at, conversation.last_inbound_at)

    def test_no_reminder_at_night_outside_the_window_or_when_done(self):
        from whatsapp.reminders import send_reminders
        self.quiet_conversation(self.at(20, 30), self.at(20, 31))
        self.assertEqual(send_reminders(self.at(22, 0), client=self.client_wa), 0)
        self.assertEqual(send_reminders(self.at(9, 0, day=20), client=self.client_wa), 1)
        Conversation.objects.all().delete()
        self.quiet_conversation(self.at(8, 0), self.at(8, 1))
        self.assertEqual(send_reminders(self.at(9, 0, day=20), client=self.client_wa), 0)
        Conversation.objects.all().delete()
        self.quiet_conversation(self.at(10), self.at(10, 1), state=Conversation.State.DONE)
        self.assertEqual(send_reminders(self.at(12), client=self.client_wa), 0)

    def test_no_reminder_on_weekends(self):
        from whatsapp.reminders import send_reminders
        self.quiet_conversation(self.at(10, day=24), self.at(10, 1, day=24))
        self.assertEqual(send_reminders(self.at(12, day=24), client=self.client_wa), 0)
        self.assertEqual(send_reminders(self.at(12, day=25), client=self.client_wa), 0)

    def test_no_reminder_when_the_patient_spoke_last(self):
        from whatsapp.reminders import send_reminders
        self.quiet_conversation(self.at(10, 5), self.at(10))
        self.assertEqual(send_reminders(self.at(12), client=self.client_wa), 0)

    def test_reminder_links_to_the_order_once_there_is_one(self):
        from whatsapp.reminders import reminder_text
        conversation = self.quiet_conversation(self.at(10), self.at(10, 1), state=Conversation.State.AWAIT_SLOT)
        conversation.order = Order.objects.create(lab=self.lab)
        self.assertIn("https://biodata.lab.test/order/", reminder_text(conversation))


@override_settings(LAB_URL_TEMPLATE="https://{slug}.lab.test", WHATSAPP_VISIT_REMINDER_TEMPLATE="visit_reminder")
class VisitReminderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")
        Lab.objects.filter(pk=cls.lab.pk).update(whatsapp_phone_number_id="123")

    def setUp(self):
        self.client_wa = ConsoleClient(output=lambda *_: None)

    def at(self, day, hour, minute=0):
        from datetime import datetime
        from django.utils import timezone
        return timezone.make_aware(datetime(2026, 10, day, hour, minute))

    def visit(self, day, hour=9, booked=None, **fields):
        return Order.objects.create(lab=self.lab, contact_phone="9 1111 2222", slot_start=self.at(day, hour),
                                    booked_at=booked or self.at(19, 10), **fields)

    def send(self, now):
        from whatsapp.visit_reminders import send_visit_reminders
        return send_visit_reminders(now, client=self.client_wa)

    def test_evening_before_once(self):
        order = self.visit(23)
        self.assertEqual(self.send(self.at(22, 17, 50)), 0)
        self.assertEqual(self.send(self.at(22, 18, 0)), 1)
        message = self.client_wa.sent[-1]
        self.assertEqual((message["to"], message["name"]), ("56911112222", "visit_reminder"))
        self.assertEqual(message["parameters"][1], "mañana, viernes 23 de octubre, entre 09:00 y 10:00")
        self.assertIn(str(order.public_id), message["parameters"][3])
        self.assertEqual(self.send(self.at(22, 18, 10)), 0)

    def test_friday_covers_the_weekend_and_monday_and_weekends_send_nothing(self):
        self.visit(24)
        self.visit(26)
        self.assertEqual(self.send(self.at(22, 18)), 0)
        self.assertEqual(self.send(self.at(24, 18)), 0)
        self.assertEqual(self.send(self.at(23, 18)), 2)
        self.assertIn("el lunes 26 de octubre, entre 09:00 y 10:00", [m["parameters"][1] for m in self.client_wa.sent])

    def test_skips_cancelled_recent_and_labs_without_whatsapp(self):
        self.visit(23, visit_status=Order.Visit.CANCELLED)
        self.visit(23, booked=self.at(22, 17))
        self.assertEqual(self.send(self.at(22, 18, 30)), 0)
        self.assertEqual(self.send(self.at(22, 19, 5)), 1)
        Lab.objects.filter(pk=self.lab.pk).update(whatsapp_phone_number_id="")
        self.visit(23, hour=11)
        self.assertEqual(self.send(self.at(22, 19, 30)), 0)

    @override_settings(WHATSAPP_VISIT_REMINDER_TEMPLATE="")
    def test_off_without_a_template(self):
        self.visit(23)
        self.assertEqual(self.send(self.at(22, 18, 30)), 0)

    def test_fasting_line(self):
        from catalog.models import Exam
        from orders.models import OrderLine
        from whatsapp.visit_reminders import parameters
        exam = Exam.objects.filter(lab=self.lab, fasting_hours__gt=0).first()
        Exam.objects.filter(pk=exam.pk).update(prep_text="")
        exam.refresh_from_db()
        order = self.visit(23)
        OrderLine.objects.create(order=order, exam=exam, selected=True, raw_text=exam.name)
        line = parameters(order, self.at(22, 18).date())[2]
        self.assertEqual(line, f"Recuerda el ayuno de {exam.fasting_hours} horas: deja de comer a las "
                               f"{slots.fasting_start(order.slot_start, exam.fasting_hours)}.")
        urine = Exam.objects.filter(lab=self.lab).exclude(pk=exam.pk).first()
        Exam.objects.filter(pk=urine.pk).update(prep_text="Trae la primera orina de la mañana")
        OrderLine.objects.create(order=order, exam=urine, selected=True, raw_text=urine.name)
        line = parameters(order, self.at(22, 18).date())[2]
        self.assertTrue(line.endswith(" Trae la primera orina de la mañana."))
        self.assertNotIn("\n", line)

    def test_rebooking_sends_the_reminder_again(self):
        order = self.visit(23)
        self.send(self.at(22, 18))
        order.refresh_from_db()
        self.assertIsNotNone(order.visit_reminder_sent_at)
        Order.objects.filter(pk=order.pk).update(visit_reminder_sent_at=None)  # what slots.book does on a new hour
        self.assertEqual(self.send(self.at(22, 18, 30)), 1)


class WhatsAppPrefillTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")

    def test_whatsapp_reuses_a_booking_only_from_the_same_phone(self):
        from django.utils import timezone
        from orders.services import prefill_details
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        Order.objects.create(lab=self.lab, patient_rut="12.345.678-5", patient_rut_valid=True, coverage=fonasa,
                             address="Plaza de Armas 444", distance_km=2.3, contact_phone="+56 9 9999 0000",
                             slot_start=timezone.now(), booked_at=timezone.now())
        other = Order.objects.create(lab=self.lab, channel=Order.Channel.WHATSAPP, contact_phone="56911112222",
                                     patient_rut="12.345.678-5", patient_rut_valid=True)
        self.assertFalse(prefill_details(other))
        same = Order.objects.create(lab=self.lab, channel=Order.Channel.WHATSAPP, contact_phone="56999990000",
                                    patient_rut="12.345.678-5", patient_rut_valid=True)
        self.assertTrue(prefill_details(same))
        web = Order.objects.create(lab=self.lab, patient_rut="12.345.678-5", patient_rut_valid=True)
        self.assertTrue(prefill_details(web))


@override_settings(WHATSAPP_NUDGE_TEMPLATE="reserva_pendiente", WHATSAPP_BOOKED_TEMPLATE="reserva_confirmada")
class WebNotifyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")
        Lab.objects.filter(pk=cls.lab.pk).update(whatsapp_phone_number_id="123")
        cls.lab.refresh_from_db()

    def setUp(self):
        self.client_wa = ConsoleClient(output=lambda *_: None)

    def at(self, hour, minute=0):
        from datetime import datetime
        from django.utils import timezone
        return timezone.make_aware(datetime(2026, 10, 22, hour, minute))

    def order(self, created, **fields):
        order = Order.objects.create(lab=self.lab, **{"contact_phone": "+56911112222", **fields})
        Order.objects.filter(pk=order.pk).update(created_at=created)
        return order

    def test_one_nudge_after_an_hour_in_the_day(self):
        from orders.notify import send_nudges
        order = self.order(self.at(10))
        self.assertEqual(send_nudges(self.at(10, 30), client=self.client_wa), 0)
        self.assertEqual(send_nudges(self.at(11, 5), client=self.client_wa), 1)
        message = self.client_wa.sent[-1]
        self.assertEqual((message["to"], message["name"]), ("56911112222", "reserva_pendiente"))
        self.assertIn(f"/order/{order.public_id}/continuar/", message["parameters"][1])
        self.assertEqual(send_nudges(self.at(11, 20), client=self.client_wa), 0)
        late = self.order(self.at(20, 30))
        self.assertEqual(send_nudges(self.at(22, 0), client=self.client_wa), 0)
        late.refresh_from_db()
        self.assertIsNone(late.nudge_sent_at)

    def test_no_nudge_once_booked_or_without_phone(self):
        from orders.notify import send_nudges
        self.order(self.at(9), slot_start=self.at(15), booked_at=self.at(9, 10))
        self.order(self.at(9), contact_phone="")
        self.order(self.at(9), channel=Order.Channel.WHATSAPP)
        self.assertEqual(send_nudges(self.at(11), client=self.client_wa), 0)

    def test_booking_confirmation(self):
        from orders.notify import send_booking_confirmation
        order = self.order(self.at(9), slot_start=self.at(15), booked_at=self.at(9, 10))
        self.assertTrue(send_booking_confirmation(order.pk, client=self.client_wa))
        message = self.client_wa.sent[-1]
        self.assertEqual(message["name"], "reserva_confirmada")
        self.assertEqual(len(message["parameters"]), 4)



@override_settings(MEDIA_ROOT=MEDIA, READER_PROVIDER="fake", JOBS_BACKEND="sync", LAB_URL_TEMPLATE="https://{slug}.lab.test")
class CenterModeFlowTests(TestCase):
    """Without home visits the bot never asks for a location and quotes without a visit fee."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        Lab.objects.filter(slug="biodata").update(home_visits=False, business=Lab.Business.PHYSIO,
                                                  address_line="Av. Providencia 1234")

    def setUp(self):
        self.lab = Lab.objects.get(slug="biodata")
        self.client_wa = ConsoleClient(output=lambda *_: None)
        self.count = 0

    def send(self, kind, **fields):
        self.count += 1
        incoming = Incoming(phone_number_id="", phone="56911112222", wa_id=f"m{self.count}", kind=kind, **fields)
        before = len(self.client_wa.sent)
        handle_incoming(incoming, client=self.client_wa, lab=self.lab)
        return self.client_wa.sent[before:]

    def test_booking_without_location(self):
        greeting = self.send("text", text="hola")
        self.assertIn("kinesiología", greeting[0]["body"])
        self.client_wa.media["img1"] = (b"fake-image", "image/jpeg")
        self.send("image", media_id="img1", mime_type="image/jpeg")
        self.send("reply", reply_id="exams_ok")
        fonasa = Coverage.objects.get(lab=self.lab, kind="fonasa")
        replies = self.send("reply", reply_id=f"cov_{fonasa.pk}")
        self.assertNotIn("location_request", [r["kind"] for r in replies])
        quote = next(r["body"] for r in replies if r["kind"] == "text" and "cotización" in r["body"])
        self.assertNotIn("Visita a domicilio", quote)
        self.assertEqual(replies[-1]["kind"], "list")
        self.assertIn("tu hora", replies[-1]["body"])
        slot_list = self.send("reply", reply_id=replies[-1]["rows"][0][0])[-1]
        self.assertIn("Te esperamos en Av. Providencia 1234", slot_list["body"])
        done = self.send("reply", reply_id=slot_list["rows"][0][0])[-1]
        self.assertIn("tu hora quedó reservada", done["body"])
        order = Conversation.objects.get(lab=self.lab, phone="56911112222").order
        self.assertEqual(order.visit_fee_clp, 0)
        self.assertTrue(order.is_booked)


@override_settings(LAB_URL_TEMPLATE="https://{slug}.lab.test", WHATSAPP_VISIT_CONFIRM_TEMPLATE="recordatorio_confirmacion")
class ConfirmationReplyTests(TestCase):
    """The reminder's quick replies confirm the visit or start choosing a new hour."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")
        Lab.objects.filter(pk=cls.lab.pk).update(whatsapp_phone_number_id="123")

    def setUp(self):
        self.client_wa = ConsoleClient(output=lambda *_: None)
        self.count = 0

    def order(self, **fields):
        from datetime import timedelta
        from django.utils import timezone
        from catalog.models import Exam
        from orders import services
        order = Order.objects.create(lab=self.lab, status=Order.Status.READY, contact_phone="+56911112222",
                                     coverage=Coverage.objects.get(lab=self.lab, kind="fonasa"), visit_fee_clp=0,
                                     slot_start=timezone.now() + timedelta(days=1), booked_at=timezone.now(), **fields)
        services.add_exam(order, Exam.objects.get(lab=self.lab, name="Hemograma"))
        return order

    def reply(self, reply_id):
        self.count += 1
        before = len(self.client_wa.sent)
        handle_incoming(Incoming(phone_number_id="123", phone="56911112222", wa_id=f"r{self.count}", kind="reply",
                                 reply_id=reply_id), client=self.client_wa, lab=self.lab)
        return self.client_wa.sent[before:]

    def test_reminder_carries_both_buttons(self):
        from datetime import datetime, timedelta
        from django.utils import timezone
        from whatsapp.visit_reminders import send_visit_reminders
        order = self.order()
        Order.objects.filter(pk=order.pk).update(slot_start=timezone.make_aware(datetime(2026, 10, 23, 9)),
                                                 booked_at=timezone.make_aware(datetime(2026, 10, 19, 9)))
        self.assertEqual(send_visit_reminders(timezone.make_aware(datetime(2026, 10, 22, 18)), client=self.client_wa), 1)
        message = self.client_wa.sent[-1]
        self.assertEqual(message["name"], "recordatorio_confirmacion")
        self.assertEqual(message["buttons"], [f"confirm_{order.public_id}", f"change_{order.public_id}"])

    def test_confirm(self):
        order = self.order()
        replies = self.reply(f"confirm_{order.public_id}")
        order.refresh_from_db()
        self.assertIsNotNone(order.patient_confirmed_at)
        self.assertEqual(order.visit_status, Order.Visit.CONFIRMED)
        self.assertIn("quedó confirmada", replies[-1]["body"])

    def test_confirm_asks_for_the_deposit_first(self):
        Lab.objects.filter(pk=self.lab.pk).update(deposit_percent=50, deposit_required=True)
        self.lab.refresh_from_db()
        order = self.order()
        replies = self.reply(f"confirm_{order.public_id}")
        order.refresh_from_db()
        self.assertIsNone(order.patient_confirmed_at)
        self.assertIn("falta pagar el abono", replies[-1]["body"])

    def test_change_offers_days_and_rebooks(self):
        order = self.order()
        replies = self.reply(f"change_{order.public_id}")
        self.assertIn("cambiar", replies[0]["body"])
        self.assertEqual(replies[-1]["kind"], "list")
        day = replies[-1]["rows"][-1][0]
        slot_list = self.reply(day)[-1]
        start = slot_list["rows"][0][0]
        done = self.reply(start)[-1]
        self.assertIn("quedó reservada", done["body"])
        order.refresh_from_db()
        from datetime import datetime
        self.assertEqual(order.slot_start, datetime.fromisoformat(start.removeprefix("slot_")))

    def test_unknown_booking(self):
        replies = self.reply("confirm_00000000-0000-0000-0000-000000000000")
        self.assertIn("No encontramos esa reserva", replies[-1]["body"])


@override_settings(WHATSAPP_REVIEW_TEMPLATE="encuesta_servicio", WHATSAPP_REVIEW_DELAY_HOURS=2)
class ReviewTests(TestCase):
    """After a visit, ask how it went: happy patients get the Google link, the rest are asked what failed."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=open("/dev/null", "w"))
        cls.lab = Lab.objects.get(slug="biodata")
        Lab.objects.filter(pk=cls.lab.pk).update(whatsapp_phone_number_id="123", ask_for_review=True,
                                                 google_review_url="https://g.page/r/biodata/review")

    def setUp(self):
        self.client_wa = ConsoleClient(output=lambda *_: None)
        self.count = 0

    def at(self, hour):
        from datetime import datetime
        from django.utils import timezone
        return timezone.make_aware(datetime(2026, 10, 22, hour))

    def done(self, completed):
        return Order.objects.create(lab=Lab.objects.get(pk=self.lab.pk), contact_phone="+56911112222",
                                    slot_start=completed, completed_at=completed, visit_status=Order.Visit.COMPLETED)

    def run_job(self, now):
        from whatsapp.reviews import send_review_requests
        return send_review_requests(now, client=self.client_wa)

    def reply(self, kind="reply", **fields):
        self.count += 1
        before = len(self.client_wa.sent)
        handle_incoming(Incoming(phone_number_id="123", phone="56911112222", wa_id=f"v{self.count}", kind=kind,
                                 **fields), client=self.client_wa, lab=Lab.objects.get(pk=self.lab.pk))
        return self.client_wa.sent[before:]

    def test_sent_once_after_the_delay(self):
        from datetime import timedelta
        order = self.done(self.at(10))
        self.assertEqual(self.run_job(self.at(11)), 0)
        self.assertEqual(self.run_job(self.at(12)), 1)
        message = self.client_wa.sent[-1]
        self.assertEqual(message["name"], "encuesta_servicio")
        self.assertEqual(message["parameters"], [self.lab.name, "toma de muestras"])
        self.assertEqual(message["buttons"][0], f"rate_5_{order.public_id}")
        self.assertEqual(len(message["buttons"]), 5)
        self.assertEqual(self.run_job(self.at(13)), 0)
        self.done(self.at(10) - timedelta(days=3))
        self.assertEqual(self.run_job(self.at(14)), 0)
        self.done(self.at(10))
        self.assertEqual(self.run_job(self.at(22)), 0)
        Lab.objects.filter(pk=self.lab.pk).update(ask_for_review=False)
        self.assertEqual(self.run_job(self.at(15)), 0)

    @override_settings(WHATSAPP_REVIEW_TEMPLATE="")
    def test_off_without_a_template(self):
        self.done(self.at(10))
        self.assertEqual(self.run_job(self.at(15)), 0)

    def test_happy_patient_gets_the_google_link(self):
        from django.utils import timezone
        order = self.done(timezone.now())
        replies = self.reply(reply_id=f"rate_5_{order.public_id}")
        order.refresh_from_db()
        self.assertEqual(order.review_rating, 5)
        self.assertIn("https://g.page/r/biodata/review", replies[-1]["body"])

    def test_unhappy_patient_is_asked_what_went_wrong(self):
        from django.utils import timezone
        order = self.done(timezone.now())
        replies = self.reply(reply_id=f"rate_2_{order.public_id}")
        self.assertIn("¿Qué podríamos haber hecho mejor?", replies[-1]["body"])
        self.assertNotIn("g.page", replies[-1]["body"])
        self.assertEqual(Conversation.objects.get(lab=self.lab).state, Conversation.State.AWAIT_FEEDBACK)
        replies = self.reply(kind="text", text="Llegaron una hora tarde")
        order.refresh_from_db()
        self.assertEqual((order.review_rating, order.review_comment), (2, "Llegaron una hora tarde"))
        self.assertIn("se lo pasamos al equipo", replies[-1]["body"])
        self.assertEqual(Conversation.objects.get(lab=self.lab).state, Conversation.State.DONE)
