from cheroot.ssl.builtin import BuiltinSSLAdapter
from cheroot.wsgi import Server
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.wsgi import get_wsgi_application


class Command(BaseCommand):
    help = (
        "Run the backend for real use, over HTTPS when HTTPS_CERT_FILE and "
        "HTTPS_KEY_FILE are set. Unlike runserver it does not reload code."
    )

    def add_arguments(self, parser):
        parser.add_argument("--host", default="0.0.0.0")
        parser.add_argument("--port", type=int, default=8000)
        parser.add_argument("--threads", type=int, default=20)

    def handle(self, *args, host, port, threads, **options):
        certificate, key = settings.HTTPS_CERT_FILE, settings.HTTPS_KEY_FILE

        if bool(certificate) != bool(key):
            raise CommandError("Set both HTTPS_CERT_FILE and HTTPS_KEY_FILE.")

        server = Server((host, port), get_wsgi_application(), numthreads=threads)

        if certificate:
            server.ssl_adapter = BuiltinSSLAdapter(certificate, key)

        scheme = "https" if certificate else "http"
        self.stdout.write(f"Serving on {scheme}://{host}:{port}")
        self.stdout.flush()

        try:
            server.start()
        except KeyboardInterrupt:
            pass
        finally:
            server.stop()
