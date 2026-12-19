from config.bootstrap import setup

setup()

from django.core.wsgi import get_wsgi_application

application = get_wsgi_application()
