from django.test import SimpleTestCase, TestCase, override_settings

from .middleware import lab_slug_from_host

SUFFIXES = [".lab.compile.cl", ".localhost"]


class LabSlugFromHostTests(SimpleTestCase):
    def test_subdomain(self):
        self.assertEqual(lab_slug_from_host("biodata.lab.compile.cl", SUFFIXES), "biodata")

    def test_localhost_subdomain_with_port(self):
        self.assertEqual(lab_slug_from_host("biodata.localhost:8000", SUFFIXES), "biodata")

    def test_www_prefix(self):
        self.assertEqual(lab_slug_from_host("www.biodata.lab.compile.cl", SUFFIXES), "biodata")

    def test_bare_host(self):
        self.assertIsNone(lab_slug_from_host("lab.compile.cl", SUFFIXES))
        self.assertIsNone(lab_slug_from_host("localhost:8000", SUFFIXES))


class StripWwwTests(TestCase):
    def test_www_redirects_to_bare_host(self):
        response = self.client.get("/panel/login/?next=/panel/", HTTP_HOST="www.demo.localhost")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "http://demo.localhost/panel/login/?next=/panel/")


class CloneLabTests(TestCase):
    def test_copies_catalog_prices_and_hours_with_its_own_look(self):
        from django.core.management import call_command
        from catalog.models import Exam, Price
        from labs.models import Lab
        call_command("seed_demo", "--slug", "demo", "--name", "Demo", stdout=open("/dev/null", "w"))
        call_command("clone_lab", "beatlab", "--name", "Beatlab", "--color", "#13a0db", "--font", "raleway",
                     "--logo-static", "labs/beatlab.png", "--lat", "-34.17", "--lng", "-70.74", stdout=open("/dev/null", "w"))
        demo, lab = Lab.objects.get(slug="demo"), Lab.objects.get(slug="beatlab")
        self.assertEqual(lab.exams.filter(active=True).count(), demo.exams.filter(active=True).count())
        self.assertEqual(Price.objects.filter(exam__lab=lab).count(), Price.objects.filter(exam__lab=demo).count())
        self.assertEqual(lab.opening_hours.count(), demo.opening_hours.count())
        self.assertEqual((lab.brand_color, lab.font_query, lab.latitude), ("#13a0db", "Raleway:wght@400;500;600;700", -34.17))
        hemo = Exam.objects.get(lab=lab, name="Hemograma")
        self.assertEqual(hemo.prices.count(), Exam.objects.get(lab=demo, name="Hemograma").prices.count())
        call_command("clone_lab", "beatlab", "--name", "Beatlab", "--color", "#13a0db", "--lat", "-34.17", "--lng", "-70.74",
                     stdout=open("/dev/null", "w"))
        self.assertEqual(Lab.objects.filter(slug="beatlab").count(), 1)
        call_command("clone_lab", "beatlab", "--name", "Beatlab", "--color", "#13a0db", "--font", "raleway",
                     "--logo-static", "labs/beatlab.png", "--lat", "-34.17", "--lng", "-70.74", stdout=open("/dev/null", "w"))
        response = self.client.get("/", HTTP_HOST="beatlab.localhost")
        self.assertContains(response, "labs/beatlab.png")
        self.assertContains(response, "family=Raleway")

    def test_center_with_its_own_catalog_and_hours(self):
        from django.core.management import call_command
        from catalog.models import Coverage
        from labs.models import Lab
        call_command("seed_demo", "--slug", "demo", "--name", "Demo", stdout=open("/dev/null", "w"))
        call_command("clone_lab", "vetdemo", "--name", "Vet", "--color", "#563199", "--lat", "-33.03", "--lng", "-71.56",
                     "--business", "vet", "--center", "--catalog", "vet", "--hours", "0-4=08:00-20:00", "5=09:00-14:00",
                     stdout=open("/dev/null", "w"))
        lab = Lab.objects.get(slug="vetdemo")
        self.assertEqual((lab.business, lab.home_visits, lab.visit_base_fee_clp), ("vet", False, 0))
        self.assertEqual(lab.single_coverage, Coverage.objects.get(lab=lab, name="Particular"))
        self.assertTrue(lab.exams.filter(name="Consulta general", active=True).exists())
        self.assertFalse(lab.exams.filter(name="Hemograma", fonasa_code__gt="").exists())
        self.assertEqual(sorted(lab.opening_hours.values_list("weekday", flat=True)), [0, 1, 2, 3, 4, 5])

    def test_health_at_home_demos_have_their_page_and_no_order_upload(self):
        from django.core.management import call_command
        call_command("seed_demo", "--slug", "demo", "--name", "Demo", stdout=open("/dev/null", "w"))
        for slug, business, service in (
                ("enfermeriatucasa", "nursing", "Curación de pie diabético"),
                ("cuidadosentuhogar", "nursing", "Curación de pie diabético"),
                ("curacionesdomicilio", "nursing", "Manejo de ostomías"),
                ("tuenfermeraencasa", "nursing", "Extracción de puntos"),
                ("situcare", "homecare", "Evaluación geriátrica"),
                ("misionmedica", "homecare", "Pediatría"),
                ("clinicapodologia", "podiatry", "Uña encarnada")):
            call_command("clone_lab", slug, "--name", slug, "--color", "#0b7a85", "--lat", "-33.42", "--lng", "-70.61",
                         "--business", business, "--catalog", slug, "--hours", "0-6=00:00-23:59",
                         stdout=open("/dev/null", "w"))
            page = self.client.get("/", headers={"host": f"{slug}.localhost"})
            self.assertContains(page, service)
            self.assertContains(page, "Lunes a domingo: las 24 horas")
            booking = self.client.get("/reservar/", headers={"host": f"{slug}.localhost"})
            self.assertContains(booking, "Comenzar")
            self.assertNotContains(booking, "orden médica")


@override_settings(LAB_HOST_SUFFIXES=[".lab.compile.cl", ".localhost"], ALLOWED_HOSTS=["*"])
class DemoTrackingTests(TestCase):
    def setUp(self):
        from labs.models import Lab
        self.lab = Lab.objects.create(name="Beatlab", slug="beatlab", track_visits=True)
        Lab.objects.create(name="Biodata", slug="biodata")

    def test_visits_and_email_opens(self):
        from django.contrib.auth.models import User
        from labs.models import DemoEvent
        chrome = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) AppleWebKit/605.1.15 Mobile/15E148"
        response = self.client.get("/?src=correo", HTTP_HOST="beatlab.lab.compile.cl", HTTP_USER_AGENT=chrome,
                                   HTTP_X_FORWARDED_FOR="200.1.2.3, 10.0.0.1")
        event = DemoEvent.objects.get()
        self.assertEqual((event.kind, event.source, event.device, event.ip, event.internal, event.bot),
                         ("visit", "correo", "mobile", "200.1.2.3", False, False))
        self.assertEqual(response.cookies["itn_v"]["domain"], ".lab.compile.cl")
        self.client.get("/static/x.css", HTTP_HOST="beatlab.lab.compile.cl")
        self.client.get("/", HTTP_HOST="biodata.lab.compile.cl")
        self.client.get("/", HTTP_HOST="beatlab.lab.compile.cl", HTTP_SEC_PURPOSE="prefetch")
        self.assertEqual(DemoEvent.objects.count(), 1)

        pixel = self.client.get("/track/correo.gif", HTTP_HOST="beatlab.lab.compile.cl",
                                HTTP_USER_AGENT="Mozilla/5.0 (via ggpht.com GoogleImageProxy)")
        self.assertEqual(pixel["Content-Type"], "image/gif")
        open_ = DemoEvent.objects.get(kind="email_open")
        self.assertEqual((open_.source, open_.bot), ("correo", True))

        admin = User.objects.create_superuser("admin", password="x")
        self.client.force_login(admin)
        self.assertEqual(self.client.get("/track/internal/", HTTP_HOST="beatlab.lab.compile.cl").cookies["itn_internal"].value, "1")
        self.client.logout()
        self.client.cookies["itn_internal"] = "1"
        self.client.get("/", HTTP_HOST="beatlab.lab.compile.cl", HTTP_USER_AGENT=chrome)
        self.assertTrue(DemoEvent.objects.filter(kind="visit").first().internal)


@override_settings(LAB_HOST_SUFFIXES=[".lab.compile.cl", ".localhost"], ALLOWED_HOSTS=["*"], LAB_PATH_BASE="",
                   LAB_URL_TEMPLATE="https://itinera.compile.cl/{slug}")
class PathAddressTests(TestCase):
    """itinera.compile.cl/<slug>/ reaches the app as app.<suffix>/<slug>/ through the Cloudflare Worker."""

    @classmethod
    def setUpTestData(cls):
        from django.core.management import call_command
        call_command("seed_demo", "--slug", "demo", "--name", "Demo", stdout=open("/dev/null", "w"))

    def test_lab_from_the_path_and_links_keep_it(self):
        from django.urls import get_script_prefix
        from orders.models import Order
        page = self.client.get("/demo/", HTTP_HOST="app.localhost")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'action="/demo/order/manual/"')
        self.assertContains(page, 'href="/static/css/app.css')
        self.assertContains(page, "/demo/order/*/*")
        response = self.client.post("/demo/order/manual/", HTTP_HOST="app.localhost")
        order = Order.objects.get()
        self.assertEqual(response["Location"], f"/demo/order/{order.public_id}/")
        self.assertEqual(self.client.get(response["Location"], HTTP_HOST="app.localhost").status_code, 200)
        self.assertEqual(get_script_prefix(), "/")
        self.assertEqual(self.client.get("/nadie/", HTTP_HOST="app.localhost").status_code, 404)

    def test_absolute_links_have_the_slug_once(self):
        from django.urls import set_script_prefix
        from labs.models import Lab
        lab = Lab.objects.get(slug="demo")
        self.assertEqual(lab.absolute_url("start"), "https://itinera.compile.cl/demo/")
        set_script_prefix("/demo/")
        try:
            self.assertEqual(lab.absolute_url("start"), "https://itinera.compile.cl/demo/")
        finally:
            set_script_prefix("/")

    def test_old_addresses_move_once_the_proxy_is_live(self):
        self.assertEqual(self.client.get("/", HTTP_HOST="demo.localhost").status_code, 200)
        with self.settings(LAB_PATH_BASE="https://itinera.compile.cl"):
            moved = self.client.get("/reservar/?src=correo", HTTP_HOST="demo.localhost")
            self.assertEqual(moved.status_code, 301)
            self.assertEqual(moved["Location"], "https://itinera.compile.cl/demo/reservar/?src=correo")
            self.assertEqual(self.client.get("/track/correo.gif", HTTP_HOST="demo.localhost").status_code, 200)
            self.assertEqual(self.client.get("/demo/", HTTP_HOST="app.localhost").status_code, 200)

    def test_reserved_slugs(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("clone_lab", "email", "--name", "X", "--color", "#000000", "--lat", "0", "--lng", "0",
                         stdout=open("/dev/null", "w"))


@override_settings(LAB_HOST_SUFFIXES=[".lab.compile.cl", ".localhost"], ALLOWED_HOSTS=["*"], LAB_PATH_BASE="",
                   LAB_URL_TEMPLATE="https://itinera.compile.cl/{slug}")
class SharePreviewTests(TestCase):
    """A shared business link shows its own title, description and picture."""

    @classmethod
    def setUpTestData(cls):
        from django.core.management import call_command
        call_command("seed_demo", "--slug", "demo", "--name", "Demo", stdout=open("/dev/null", "w"))

    def test_meta_tags_and_picture(self):
        import io
        from PIL import Image
        from labs.models import Lab
        from labs.share import version
        lab = Lab.objects.get(slug="demo")
        page = self.client.get("/demo/", HTTP_HOST="app.localhost")
        self.assertContains(page, '<meta property="og:title" content="Demo · Toma de muestras a domicilio">')
        self.assertContains(page, '<meta property="og:url" content="https://itinera.compile.cl/demo/">')
        self.assertContains(page, f'content="https://itinera.compile.cl/demo/share.jpg?v={version(lab)}"')
        self.assertContains(page, 'name="twitter:card" content="summary_large_image"')
        picture = self.client.get("/demo/share.jpg", HTTP_HOST="app.localhost")
        self.assertEqual(picture["Content-Type"], "image/jpeg")
        self.assertEqual(Image.open(io.BytesIO(picture.content)).size, (1200, 630))
        Lab.objects.filter(pk=lab.pk).update(headline="Exámenes sin salir de casa", brand_color="#123456")
        lab.refresh_from_db()
        self.assertNotEqual(version(lab), version(Lab(name="Demo", slug="demo")))
        self.assertContains(self.client.get("/demo/", HTTP_HOST="app.localhost"), "Exámenes sin salir de casa")
