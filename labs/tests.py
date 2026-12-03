from django.test import SimpleTestCase, TestCase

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
