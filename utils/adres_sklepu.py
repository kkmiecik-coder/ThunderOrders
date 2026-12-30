"""Ustalony adres sklepu.

Linki bezwzględne (maile, kody QR, odpowiedzi API) powstają z nagłówka Host żądania.
Aplikacja przyjmuje tylko hosty z `ALLOWED_HOSTS`; przy każdym innym buduje linki
z głównego adresu sklepu (`CANONICAL_HOST`).
"""


def _bez_portu(host):
    host = (host or '').strip().lower()
    if host.startswith('['):                      # IPv6: [::1]:5001
        return host.split(']')[0] + ']'
    return host.split(':')[0]


class UstalonyHost:
    """Warstwa WSGI: podmienia nieznany Host na główny adres sklepu."""

    def __init__(self, wsgi_app, config):
        self.wsgi_app = wsgi_app
        self.config = config

    def __call__(self, environ, start_response):
        host = environ.get('HTTP_HOST') or environ.get('SERVER_NAME')
        if _bez_portu(host) not in self.config['ALLOWED_HOSTS']:
            environ['HTTP_HOST'] = self.config['CANONICAL_HOST']
        return self.wsgi_app(environ, start_response)
