import sys
# Eventlet monkey_patch — robiony EXCLUSIVE w entry pointach:
# - wsgi_ws.py (proces Socket.IO): tak, przed importem app
# - wsgi.py (proces HTTP gthread): nie, gthread nie wymaga eventletu
# - flask run (dev): nie, werkzeug devserver używa threading
# - python app.py (direct, dev z socketio.run): patrz blok if __name__ niżej
#
# NIE robimy monkey_patch przy imporcie modułu app — to powoduje "RLock not
# greened" gdy proces HTTP gthread importuje to (np. przez wsgi.py).

import os
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from flask import Flask, render_template, redirect, url_for as flask_url_for, request, abort, jsonify, current_app
from markupsafe import Markup
from werkzeug.middleware.proxy_fix import ProxyFix
from utils.timeutil import format_pl_input, get_display_timezones, iso_utc, parse_pl_input, to_pl, utcnow
url_for = flask_url_for  # alias dla reszty kodu w app.py

# Sentry - error tracking (inicjalizacja przed create_app)
import sentry_sdk

def _sentry_before_send(event, hint):
    """
    Odfiltrowuje szum z bezczynnych/zerwanych połączeń WebSocket: eventlet rzuca
    TimeoutError na recv() w /socket.io/ gdy klient zniknie. To nie jest błąd
    aplikacji (cały stacktrace jest w warstwie engineio/eventlet) — nie
    raportujemy. Pozostałe TimeoutError-y przechodzą normalnie.
    """
    exc_info = hint.get('exc_info') if hint else None
    if exc_info:
        exc_type = exc_info[0]
        if exc_type is not None and issubclass(exc_type, TimeoutError):
            url = (event.get('request') or {}).get('url') or ''
            if '/socket.io/' in url:
                return None
    return event


sentry_dsn = os.getenv('SENTRY_DSN')
if sentry_dsn:
    sentry_sdk.init(
        dsn=sentry_dsn,
        traces_sample_rate=0.2,
        environment=os.getenv('FLASK_ENV', 'production'),
        send_default_pii=False,
        before_send=_sentry_before_send,
    )
    # engineio.server loguje na ERROR czysto protokołowy szum (np. "Invalid
    # session <sid>" gdy klient ma nieaktualne socket.io session id po
    # restarcie). To nie błąd aplikacji — niech Sentry tego nie zbiera.
    from sentry_sdk.integrations.logging import ignore_logger
    ignore_logger('engineio.server')

# Import rozszerzeń z extensions.py (rozwiązuje circular imports)
from extensions import db, migrate, login_manager, mail, csrf, executor, limiter, socketio, jwt

# Strefa czasowa dla Polski
POLAND_TZ = ZoneInfo('Europe/Warsaw')


def create_app(config_name=None):
    """
    Application Factory Pattern
    Tworzy i konfiguruje instancję aplikacji Flask
    """
    app = Flask(__name__)

    # Za reverse-proxy (Nginx) — odczytuj prawdziwy IP klienta z X-Forwarded-For.
    # Bez tego request.remote_addr zwraca 127.0.0.1 i rate-limiter traktuje wszystkich jako ten sam IP.
    # Host bierzemy wyłącznie z nagłówka Host (x_host=0) i tylko z listy ALLOWED_HOSTS.
    from utils.adres_sklepu import UstalonyHost
    app.wsgi_app = ProxyFix(UstalonyHost(app.wsgi_app, app.config), x_for=1, x_proto=1, x_host=0)

    # Konfiguracja logowania - upewnij się że logi INFO trafiają do stdout (Gunicorn/journalctl)
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )

    # Załaduj konfigurację
    if config_name is None:
        config_name = os.getenv('FLASK_ENV', 'development')

    from config import config
    app.config.from_object(config[config_name])

    # Inicjalizuj rozszerzenia
    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    mail.init_app(app)
    csrf.init_app(app)
    jwt.init_app(app)

    @jwt.token_in_blocklist_loader
    def _mobile_token_revoked(jwt_header, jwt_payload):
        from modules.api_mobile.models import MobileTokenBlocklist
        return MobileTokenBlocklist.contains(jwt_payload['jti'])

    # Każde żądanie z tokenem sprawdza też, czy konto jest dziś aktywne.
    @jwt.user_lookup_loader
    def _jwt_user(jwt_header, jwt_payload):
        from modules.auth.models import User
        user = db.session.get(User, int(jwt_payload['sub']))
        return user if user is not None and user.is_active else None

    # Błędy warstwy JWT w kopercie API mobilnego ({"success": false, "error": {...}})
    # zamiast domyślnego {"msg": ...}. Statusy bez zmian (401/422) — interceptor
    # w aplikacji mobilnej odświeża token tylko na 401.
    def _jwt_err(code, message, status):
        return jsonify({'success': False, 'error': {'code': code, 'message': message}}), status

    @jwt.unauthorized_loader
    def _jwt_missing(reason):
        return _jwt_err('authorization_required', 'Wymagana autoryzacja.', 401)

    @jwt.invalid_token_loader
    def _jwt_invalid(reason):
        return _jwt_err('invalid_token', 'Nieprawidłowy token.', 422)

    @jwt.user_lookup_error_loader
    def _jwt_user_error(jwt_header, jwt_payload):
        from modules.auth.models import User
        if db.session.get(User, int(jwt_payload['sub'])) is None:
            return _jwt_err('user_not_found', 'Nie znaleziono użytkownika.', 401)
        return _jwt_err('account_inactive', 'Konto jest nieaktywne.', 403)

    @jwt.expired_token_loader
    def _jwt_expired(jwt_header, jwt_payload):
        return _jwt_err('token_expired', 'Token wygasł.', 401)

    @jwt.revoked_token_loader
    def _jwt_revoked(jwt_header, jwt_payload):
        return _jwt_err('token_revoked', 'Token został unieważniony.', 401)

    executor.init_app(app)
    limiter.init_app(app)
    socketio_origins = app.config.get('SOCKETIO_CORS_ORIGINS', [
        'https://thunderorders.cloud',
        'http://localhost:5001',
        'http://localhost:8090',  # lokalny nginx (smoke/stress test)
        'http://127.0.0.1:8090',
    ])
    async_mode = 'eventlet' if 'eventlet' in sys.modules else 'threading'
    socketio_kwargs = dict(
        async_mode=async_mode,
        cors_allowed_origins=socketio_origins,
        ping_timeout=60,
        ping_interval=25,
    )
    message_queue = app.config.get('SOCKETIO_MESSAGE_QUEUE')
    if message_queue:
        socketio_kwargs['message_queue'] = message_queue
    socketio.init_app(app, **socketio_kwargs)

    # OAuth (Google, Facebook login)
    from utils.oauth import init_oauth
    init_oauth(app)

    # Konfiguracja Flask-Login
    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Zaloguj się, aby uzyskać dostęp do tej strony.'
    login_manager.login_message_category = 'warning'

    # User loader dla Flask-Login (zostanie uzupełniony w module auth)
    @login_manager.user_loader
    def load_user(user_id):
        # Import tutaj aby uniknąć circular imports
        from modules.auth.models import User
        # Odrzuca konta nieaktywne i sesje sprzed zmiany hasła (odcisk w identyfikatorze sesji).
        return User.load_user_from_session_id(user_id)

    # Rejestracja blueprintów (modułów)
    register_blueprints(app)

    # Shared state w Redis (z fallbackiem na in-memory).
    # Init PO register_blueprints, bo modules.offers.__init__ ładuje routes
    # które mają wewnętrzne zależności (uniknięcie circular import).
    from modules.offers.redis_state import init_state
    init_state(app.config.get('REDIS_URL'))

    # Error handlers (strony błędów)
    register_error_handlers(app)

    # Context processors (zmienne globalne w templates)
    register_context_processors(app)

    # Template filters (filtry Jinja2)
    register_template_filters(app)

    # Utwórz folder uploads jeśli nie istnieje
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

    # CLI commands
    register_cli_commands(app)

    # Sentry - identyfikacja użytkownika przy błędach
    @app.before_request
    def sentry_set_user():
        from flask_login import current_user
        if current_user.is_authenticated:
            sentry_sdk.set_user({
                'id': current_user.id,
                'role': current_user.role,
            })
        else:
            sentry_sdk.set_user(None)

    # Maintenance mode check (cache dostępny globalnie przez app.maintenance_cache)
    app.maintenance_cache = {'enabled': False, 'checked_at': 0}

    @app.before_request
    def check_maintenance_mode():
        import time
        from flask_login import current_user
        from flask import g

        # Cache na 10 sekund (nie bije w DB na każdym requeście)
        now = time.time()
        if now - app.maintenance_cache['checked_at'] > 10:
            from modules.auth.models import Settings
            app.maintenance_cache['enabled'] = Settings.get_value('maintenance_mode', False)
            app.maintenance_cache['checked_at'] = now

        g.maintenance_mode = app.maintenance_cache['enabled']

        if not app.maintenance_cache['enabled']:
            return None

        # Przepuść statyczne pliki, auth endpointy ORAZ webhook deployu.
        # /deploy/ MUSI działać w trybie konserwacji — inaczej maintenance blokuje
        # auto-deploy (GitHub webhook dostaje 503), czyli tryb włączony właśnie po to,
        # by spokojnie wdrożyć kod, uniemożliwia jego pobranie. Webhook ma własną
        # weryfikację podpisu GitHub, więc wyłączenie z maintenance jest bezpieczne.
        path = request.path
        if (path.startswith('/static/') or
            path.startswith('/.well-known/') or
            path.startswith('/deploy/') or
            path in ('/auth/login', '/auth/logout') or
            path.startswith('/auth/callback')):
            return None

        # API mobilne: health i app-version działają w maintenance (apka wykrywa
        # stan serwera), reszta dostaje JSON 503 w kopercie kontraktu — nie HTML.
        if path.startswith('/api/mobile/'):
            if path in ('/api/mobile/v1/health', '/api/mobile/v1/app-version'):
                return None
            from modules.auth.models import Settings
            msg = (Settings.get_value('maintenance_message', '')
                   or 'Przerwa techniczna. Spróbuj ponownie za chwilę.')
            return jsonify({'success': False,
                            'error': {'code': 'maintenance', 'message': msg}}), 503

        # Przepuść adminów i moderatorów
        if current_user.is_authenticated and current_user.role in ('admin', 'mod'):
            return None

        # Blokuj — AJAX/API → JSON, reszta → HTML
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            from modules.auth.models import Settings
            msg = Settings.get_value('maintenance_message', '') or 'Strona w przerwie technicznej. Wrócimy wkrótce!'
            return jsonify({'maintenance': True, 'message': msg}), 503

        from modules.auth.models import Settings
        msg = Settings.get_value('maintenance_message', '')
        eta = Settings.get_value('maintenance_eta', '')
        return render_template('errors/503.html',
                               maintenance_message=msg,
                               maintenance_eta=eta), 503

    # Security headers
    @app.after_request
    def set_security_headers(response):
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-XSS-Protection'] = '1; mode=block'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'

        # HSTS — wymuszaj HTTPS przez 1 rok (tylko w produkcji)
        if not app.debug:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'

        # Content-Security-Policy
        csp = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' 'unsafe-eval' "
                "https://www.googletagmanager.com https://www.google-analytics.com "
                "https://unpkg.com https://challenges.cloudflare.com "
                "https://cdn.jsdelivr.net https://cdn.socket.io https://cdnjs.cloudflare.com https://cdn.quilljs.com "
                "https://browser.sentry-cdn.com; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdn.quilljs.com https://unpkg.com https://cdn.jsdelivr.net; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data: blob: https://www.google-analytics.com https://*.googleusercontent.com https://*.basemaps.cartocdn.com; "
            "connect-src 'self' wss://thunderorders.cloud ws://localhost:* "
                "https://www.google-analytics.com https://analytics.google.com https://region1.google-analytics.com https://challenges.cloudflare.com "
                "https://*.ingest.sentry.io https://*.ingest.de.sentry.io; "
            "frame-src 'self' https://challenges.cloudflare.com; "
            "object-src 'none'; "
            "base-uri 'self'"
        )
        # Strona z mapą paczkomatów InPost (Geowidget v5, w ramce formularza adresu)
        # ładuje skrypty, kafelki i dane z serwerów InPostu — tylko tam luźniejsze CSP.
        if request.path == '/client/shipping/mapa-paczkomatow':
            csp = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://geowidget.inpost.pl https://*.inpost.pl; "
                "style-src 'self' 'unsafe-inline' https://geowidget.inpost.pl https://*.inpost.pl https://fonts.googleapis.com; "
                "font-src 'self' data: https:; "
                "img-src 'self' data: blob: https:; "
                "connect-src 'self' https:; "
                "worker-src 'self' blob:; "
                "frame-ancestors 'self'; "
                "object-src 'none'; "
                "base-uri 'self'"
            )
        response.headers['Content-Security-Policy'] = csp

        # Allow Service Worker to control the entire site
        if request.path.endswith('/sw.js'):
            response.headers['Service-Worker-Allowed'] = '/'

        # Dynamiczne strony HTML nie mogą być cache'owane przez przeglądarkę.
        # Bez no-store admin widzi nieaktualny render (np. zaniżoną kwotę
        # w potwierdzeniach płatności) aż do hard-refresh. Pliki statyczne
        # (mają własny Cache-Control) i odpowiedzi JSON są pomijane przez
        # filtr po mimetype 'text/html'.
        if response.mimetype == 'text/html' and 'Cache-Control' not in response.headers:
            response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            response.headers['Pragma'] = 'no-cache'
        return response

    return app


def register_blueprints(app):
    """
    Rejestruje wszystkie blueprinty (moduły aplikacji)
    Lazy loading - blueprinty są ładowane tylko gdy potrzebne
    """

    # Import blueprintów (zostaną stworzone w kolejnych etapach)
    # Na razie są zakomentowane - odkomentujemy gdy je stworzymy

    # Auth module
    from modules.auth import auth_bp
    app.register_blueprint(auth_bp, url_prefix='/auth')

    # Client module
    from modules.client import client_bp
    app.register_blueprint(client_bp, url_prefix='/client')

    # Admin module
    from modules.admin import admin_bp
    app.register_blueprint(admin_bp, url_prefix='/admin')

    # Products module
    from modules.products import products_bp
    app.register_blueprint(products_bp)

    # Orders module
    from modules.orders import orders_bp
    app.register_blueprint(orders_bp)

    # Offers module (publiczne strony sprzedaży — exclusive, pre-order)
    # CSRF exempt per-endpoint (reserve, release, extend, restore, place-order, subscribe-notification)
    from modules.offers import offers_bp
    app.register_blueprint(offers_bp)

    # API module (AJAX requests — JS sends X-CSRFToken header from meta tag)
    from modules.api import api_bp
    app.register_blueprint(api_bp, url_prefix='/api')

    # Analytics API (JS sends X-CSRFToken header)
    from modules.api.analytics import analytics_bp
    app.register_blueprint(analytics_bp)

    # Imports module (JS sends X-CSRFToken header)
    from modules.imports import imports_bp
    app.register_blueprint(imports_bp)

    # Public module (strony publiczne bez logowania - kolekcja, QR upload)
    from modules.public import public_bp
    csrf.exempt(public_bp)
    app.register_blueprint(public_bp)

    # Profile module (wspólny dla wszystkich ról)
    from modules.profile import profile_bp
    app.register_blueprint(profile_bp, url_prefix='/profile')

    # Payments module
    from modules.payments import payments_bp
    app.register_blueprint(payments_bp)

    # Feedback module (ankiety i zbieranie opinii)
    from modules.feedback import feedback_bp
    app.register_blueprint(feedback_bp)

    # Notifications module (CSRF exempt per-endpoint: subscribe, unsubscribe)
    from modules.notifications import notifications_bp
    app.register_blueprint(notifications_bp, url_prefix='/notifications')

    # Tracking module (QR campaign tracking & analytics)
    from modules.tracking import tracking_bp
    app.register_blueprint(tracking_bp)

    # Achievements module (JS sends X-CSRFToken header)
    from modules.achievements import achievements_bp
    app.register_blueprint(achievements_bp, url_prefix='/achievements')

    # Contests module (losowania dla klientów)
    from modules.contests import contests_bp
    app.register_blueprint(contests_bp)

    # Rozdział gratisowych kart
    from modules.gift_cards import gift_cards_bp
    app.register_blueprint(gift_cards_bp)

    # Pupile (tamagotchi) — etap 1: same modele; trasy dochodzą w etapie 4
    from modules.pets import pets_bp, pets_admin_bp
    app.register_blueprint(pets_bp)
    app.register_blueprint(pets_admin_bp)

    # Shop module (client on-hand shop — no url_prefix, routes have full paths)
    from modules.client.shop import shop_bp
    app.register_blueprint(shop_bp)

    # Deploy webhook (GitHub auto-deploy) - exempt from CSRF (uses HMAC signature)
    from modules.deploy import deploy_bp
    app.register_blueprint(deploy_bp)
    csrf.exempt(deploy_bp)

    # Mobile API (JWT, no session/CSRF) — url_prefix wbudowany w blueprint
    from modules.api_mobile import api_mobile_bp
    csrf.exempt(api_mobile_bp)
    app.register_blueprint(api_mobile_bp)

    # Service Worker served from root scope
    @app.route('/sw.js')
    def service_worker():
        from flask import send_from_directory, make_response
        response = make_response(send_from_directory(app.static_folder, 'sw.js'))
        response.headers['Content-Type'] = 'application/javascript'
        response.headers['Service-Worker-Allowed'] = '/'
        response.headers['Cache-Control'] = 'no-cache'
        return response

    # Digital Asset Links / Associated Domains dla apki mobilnej
    # (autofill haseł: iCloud Keychain + Google Password Manager).
    # Wymagania platform: serwowane po HTTPS, status 200, BEZ przekierowań,
    # Content-Type: application/json. AASA celowo BEZ rozszerzenia .json.
    # Trasy są jawne i dwusegmentowe, więc catch-all offers_bp /<token>
    # (jeden segment) ich nie przechwytuje. Wyłączone z maintenance niżej.
    @app.route('/.well-known/apple-app-site-association')
    def apple_app_site_association():
        return jsonify({
            "webcredentials": {
                "apps": ["7LYBV3242V.cloud.thunderorders.mobile"]
            }
        })

    @app.route('/.well-known/assetlinks.json')
    def android_assetlinks():
        # Tablica fingerprintów: pierwszy = debug keystore (buildy testowe).
        # Przy publikacji dojdzie drugi odcisk (release / Play App Signing).
        return jsonify([{
            "relation": ["delegate_permission/common.get_login_creds"],
            "target": {
                "namespace": "android_app",
                "package_name": "cloud.thunderorders.mobile",
                "sha256_cert_fingerprints": [
                    "42:4E:0A:0A:CA:2A:D2:DC:D0:01:6E:FB:8B:28:03:B6:4E:EE:07:82:77:40:18:73:8A:D5:D9:06:FE:A7:72:F1"
                ]
            }
        }])

    # Offline page (for Service Worker fallback)
    @app.route('/offline')
    def offline():
        return render_template('errors/offline.html')

    # Strona główna - smart redirect
    @app.route('/')
    def index():
        """
        Strona główna:
        - Przed datą premiery (1 kwietnia 2026) → Countdown page
        - Po premierze, niezalogowany → Strona logowania
        - Po premierze, zalogowany → Dashboard
        """
        from flask_login import current_user
        from datetime import datetime

        LAUNCH_DATE = datetime(2026, 4, 4, 20, 0, 0, tzinfo=POLAND_TZ)

        if datetime.now(POLAND_TZ) < LAUNCH_DATE:
            return render_template('public/countdown.html')

        if current_user.is_authenticated:
            # Redirect zalogowanych użytkowników na dashboard
            if current_user.role in ['admin', 'mod']:
                return redirect(url_for('admin.dashboard'))
            else:
                return redirect(url_for('client.dashboard'))
        else:
            # Pokaż stronę logowania dla niezalogowanych
            return redirect(url_for('auth.login'))

    # URL shortcuts
    @app.route('/login')
    def login_shortcut():
        return redirect(url_for('auth.login'))

    @app.route('/register')
    def register_shortcut():
        return redirect(url_for('auth.register'))

    # Polityka Prywatności (RODO-compliant)
    @app.route('/privacy-policy')
    def privacy_policy():
        """
        Strona polityki prywatności (RODO/GDPR compliance)
        Dostępna publicznie dla wszystkich użytkowników
        """
        return render_template('legal/privacy_policy.html')

    # Przełączanie widoku admin ↔ klient
    @app.route('/switch-view')
    def switch_view():
        """
        Przełącza admin/mod między widokiem admina a widokiem klienta.
        Zamienia prefix /admin/ ↔ /client/ w bieżącym URL.
        Jeśli docelowa strona nie istnieje, przekierowuje na dashboard.
        """
        from flask_login import current_user
        from werkzeug.exceptions import NotFound
        from urllib.parse import urlparse

        if not current_user.is_authenticated:
            return redirect(url_for('auth.login'))

        if current_user.role not in ('admin', 'mod'):
            abort(403)

        referrer = request.args.get('next') or request.referrer or '/'
        parsed = urlparse(referrer)
        path = parsed.path

        if path.startswith('/admin'):
            # Przełącz na widok klienta
            new_path = '/client' + path[len('/admin'):]
            fallback = url_for('client.dashboard')
        elif path.startswith('/client'):
            # Przełącz na widok admina
            new_path = '/admin' + path[len('/client'):]
            fallback = url_for('admin.dashboard')
        else:
            # Strona bez prefixu - przejdź na dashboard przeciwnego widoku
            return redirect(url_for('client.dashboard'))

        # Sprawdź czy docelowa ścieżka istnieje
        adapter = app.url_map.bind('')
        try:
            adapter.match(new_path)
            return redirect(new_path)
        except NotFound:
            return redirect(fallback)
        except Exception:
            return redirect(new_path)


def _przetworz_dostawy(dry_run=False):
    """Jeden przebieg obsługi dostaw: przypomnienia + automatyczne domykanie.

    Wydzielone z komendy CLI, na poziomie modułu (poza register_cli_commands),
    żeby dało się to przetestować bez runnera Click.

    Obie fazy pomijają zlecenia źródłowe paczek zbiorczych (consolidated_into_id
    IS NULL) — paczka zbiorcza domyka się jako całość, a propagacja zjeżdża na źródła.

    Obie fazy są też porcjowane tym samym `autocomplete_batch`, ale budżet mają
    RÓŻNY — limit podwójny ma wyłącznie faza 2:
      - obie fazy: twardy `.limit()` w SQL — jeden przebieg TKNIE najwyżej N
        zleceń, niezależnie od tego, czy powstały z nich jakiekolwiek wiadomości;
      - faza 2 dodatkowo: licznik wiadomości — bo domknięcie automatem powiadamia
        WSZYSTKICH uczestników paczki zbiorczej, więc N zleceń może znaczyć
        wielokrotnie więcej maili w jednym batchu SMTP z odstępem 2 s. Fazę 2
        kończy ten z dwóch budżetów, który wyczerpie się pierwszy.
    Faza 1 drugiego budżetu nie ma i mieć nie powinna: przypomnienie idzie co
    najwyżej do lidera, więc licznik wiadomości nigdy nie wystrzeliłby przed
    końcem listy (uzasadnienie przy `.limit()` fazy 1 niżej). Pierwszy przebieg
    po wdrożeniu widzi całą historię naraz (backfill uzupełnia shipped_at w tym
    samym przebiegu, ~1800 zleceń), więc te budżety są jedyną rzeczą, która stoi
    między cronem a przemieleniem całej zaległości w jednej iteracji.

    Returns:
        dict: {'backfill': dict, 'przypomnienia': int, 'domkniete': int}
    """
    from datetime import timedelta

    from modules.orders.delivery_backfill import odtworz_shipped_at
    from modules.orders.delivery_config import pobierz_konfig_dostawy
    from modules.orders.models import ShippingRequest
    from modules.orders.wms_utils import (
        ZlecenieJuzDostarczone, ZlecenieZrodloweNieDomykane, dostarcz_zlecenie)
    from utils.email_manager import EmailManager
    from utils.email_sender import send_email_batch_sync
    from utils.push_manager import PushManager

    # Historia sprzed wdrożenia nie ma shipped_at — bez tego automat (i --dry-run)
    # nigdy nie zobaczyłby zaległości, o którą tu chodzi. Dlatego backfill wołamy
    # ZAWSZE, także w --dry-run — z dry_run=True odtworz_shipped_at() robi flush
    # zamiast commit (zmiany widoczne w tej transakcji dla obu faz niżej, ale nic
    # nie trafia trwale do bazy). Na końcu tej funkcji, w trybie dry_run, robimy
    # db.session.rollback() — dlatego żadna z faz PONIŻEJ nie może w trybie dry_run
    # wołać commit(), bo rollback cofnąłby tylko flush z backfillu, nie zapisane dane.
    backfill = odtworz_shipped_at(dry_run=dry_run)

    konfig = pobierz_konfig_dostawy()
    teraz = utcnow()
    wynik = {'backfill': backfill, 'przypomnienia': 0, 'domkniete': 0}

    def _wyslane_wczesniej_niz(dni):
        return (
            ShippingRequest.query
            .filter(ShippingRequest.status == 'wyslane')
            .filter(ShippingRequest.consolidated_into_id.is_(None))
            .filter(ShippingRequest.shipped_at.isnot(None))
            .filter(ShippingRequest.shipped_at <= teraz - timedelta(days=dni))
        )

    def _ilu_adresatow_domkniecia(sr):
        """Ilu adresatów dostałoby mail o domknięciu — BEZ renderowania szablonu.

        Odwzorowuje EmailManager._odbiorcy_dostawy: paczka zbiorcza pisze do
        każdego uczestnika, który ma konto z adresem (pozostałych ta funkcja
        pomija, więc liczenie wszystkich uczestników zawyżało podgląd), zwykłe
        zlecenie ma jednego adresata albo żadnego. Samego _odbiorcy_dostawy tu
        wołać nie można: buduje kontekst maila przez url_for(_external=True),
        a --dry-run wywołany z testu może nie mieć kontekstu żądania.
        """
        if sr.is_consolidation:
            return sum(1 for uczestnik in sr.consolidation_participants
                       if uczestnik['user'] and uczestnik['user'].email)
        return 1 if EmailManager._adresat_zlecenia(sr)[0] else 0

    def _jest_komu_przypomniec(sr):
        """Czy przypomnienie ma w ogóle adresata — BEZ budowania wiadomości.

        Odwzorowuje EmailManager._odbiorcy_dostawy zawężone filtrem `czy_lider`,
        którym build_delivery_confirmation_message przycina listę: przypomnienie
        idzie WYŁĄCZNIE do osoby, na której adres paczkę nadano. Dla paczki
        zbiorczej to uczestnik wskazany przez lead_source_request_id, o ile ma
        konto z adresem; dla zwykłego zlecenia — jego adresat.

        Dlaczego nie zawołać wprost _odbiorcy_dostawy, skoro build_* zrobił to
        linię wyżej: to byłoby jego DRUGIE wywołanie w tym samym przebiegu, a ono
        nie jest darmowe ani ciche. Buduje na nowo kontekst każdego adresata
        (_kontekst_dostawy → url_for(_external=True)) i DRUGI RAZ loguje WARNING
        o każdym uczestniku paczki bez adresu e-mail — a zdublowane ostrzeżenia
        pod rząd to fałszywy trop dla kogoś, kto czyta log produkcyjny.
        """
        if sr.is_consolidation:
            return any(
                uczestnik['source_request'].id == sr.lead_source_request_id
                and uczestnik['user'] and uczestnik['user'].email
                for uczestnik in sr.consolidation_participants)
        return bool(EmailManager._adresat_zlecenia(sr)[0])

    # Całe porcjowanie obu faz stoi w try/finally, żeby gwarancja rollbacku w
    # --dry-run była jawna W TEJ FUNKCJI, a nie przypadkowym skutkiem ubocznym
    # teardownu kontekstu Flaska w _with_request_context (tak było wcześniej —
    # bezpieczne dziś, ale wyłącznie dzięki temu, że wywołujący akurat sprząta po
    # sobie w ten konkretny sposób).
    try:
        # === Faza 1: przypomnienia ===
        # Globalny przełącznik maila (admin, templates/admin/orders/settings.html)
        # jest tu warunkiem WEJŚCIA do fazy, a nie tylko filtrem w środku: przy
        # wyłączonym mailu build_* nie zbuduje żadnej wiadomości, pusha wysyłamy
        # dopiero po udanym mailu, a oznaczyć kandydata mimo to nie wolno (stan
        # odwracalny — patrz niżej). Cała faza jest wtedy no-opem, ale jej przemielenie
        # NIE jest darmowe: na każdego kandydata z zaległości szła jedna linia INFO
        # („notification is disabled, skipping" z build_*) ORAZ — bo odbiorca istnieje,
        # a lista wiadomości i tak jest pusta — jedna linia ERROR „odbiorca jest, ale
        # prepare_email nie oddał wiadomości", czyli fałszywa diagnoza wskazująca na
        # błąd renderu tam, gdzie admin po prostu wyłączył powiadomienie. Tego pilnuje
        # test_wylaczony_globalnie_mail_nie_wchodzi_w_faze_przypomnien.
        if konfig['reminder_enabled'] and EmailManager.is_email_enabled(
                'notify_delivery_confirmation'):
            kandydaci_q = (
                _wyslane_wczesniej_niz(konfig['reminder_days'])
                .filter(ShippingRequest.delivery_reminder_sent_at.is_(None))
            )
            # BEZ filtra po ShippingRequest.user_id (był tu wcześniej — patrz dług
            # #2). Faza 2 (domykanie) niżej takiego filtra nie ma i to ONA ma rację:
            # to, kto faktycznie dostanie maila, ustala warstwa mailowa
            # (EmailManager._adresat_zlecenia / _odbiorcy_dostawy), nie SQL tutaj.
            # Dla zwykłego zlecenia z usuniętym kontem ta warstwa i tak schodzi na
            # e-mail z zamówienia, więc filtr w SQL wykluczał kandydatów, którym
            # mail by poszedł. Dla paczki zbiorczej patrzy na WŁASNE konto każdego
            # uczestnika, nie na sr.user_id paczki (to tylko kopia konta lidera z
            # chwili konsolidacji, zerowana przez ON DELETE SET NULL, gdy tamto
            # konto zniknie) — ale UWAGA: przypomnienie i tak idzie wyłącznie do
            # lidera, więc paczka z usuniętym kontem lidera przypomnienia NIE
            # dostanie ani teraz, ani wcześniej. Zmienia się dla niej tylko tyle,
            # że zamiast być niewidzialna dla fazy 1, zostanie w niej raz oznaczona
            # jako obsłużona (patrz `bez_odbiorcy` niżej) i przestanie wracać.
            # Sens usunięcia filtra jest więc podwójny: realnie ratuje przypomnienia
            # zwykłym zleceniom bez konta i ujednolica obie fazy — SQL wybiera
            # kandydatów po stanie przesyłki (status/wiek), a brak odbiorcy
            # rozstrzyga się tam, gdzie się go faktycznie ustala.
            if konfig['autocomplete_enabled']:
                # Zlecenie starsze niż autocomplete_days łapie się już do fazy 2 i za
                # chwilę zostanie domknięte — przypominanie o nim to szum, a przy
                # zaległości pierwsi klienci dostawali oba maile w odstępie minut.
                # Warunek jest zależny od przełącznika automatu: przy WYŁĄCZONYM
                # domykaniu faza 2 nie ruszy, więc bezwarunkowe pomijanie zostawiłoby
                # najstarsze paczki zupełnie bez przypomnienia.
                kandydaci_q = kandydaci_q.filter(
                    ShippingRequest.shipped_at
                    > teraz - timedelta(days=konfig['autocomplete_days']))

            # Porcja fazy 1 to sam `.limit()` w SQL, bez drugiego budżetu na
            # wiadomości jak w fazie 2: przypomnienie idzie WYŁĄCZNIE do lidera
            # paczki (build_delivery_confirmation_message zwraca co najwyżej jedną
            # wiadomość na zlecenie, konsolidacja tego nie zmienia), więc licznik
            # wiadomości nie miałby jak wystrzelić przed końcem listy — byłby
            # martwym kodem udającym zabezpieczenie. Bez `.limit()` przebieg przy
            # WYŁĄCZONYM automacie ładował do sesji całą zaległość (~1800 wierszy
            # po backfillu): okno kandydatów nie ma wtedy dolnej granicy, bo warunek
            # „młodsze niż autocomplete_days" wyżej jest zależny od tamtej fazy.
            # Kandydat, z którego nie powstała wiadomość, zajmuje teraz miejsce
            # w porcji: przy braku odbiorcy dokładnie raz (dostaje trwały znacznik),
            # przy nieudanym złożeniu wiadomości w każdym przebiegu — i tak ma być,
            # bo alternatywą jest cicha utrata przypomnienia; log jest wtedy na ERROR.
            kandydaci = (
                kandydaci_q
                .order_by(ShippingRequest.shipped_at.asc())
                .limit(konfig['autocomplete_batch'])
                .all()
            )

            zadania = []
            # Kandydat, dla którego build_* nie zwrócił ŻADNEJ wiadomości. Pusta
            # lista ma TRZY przyczyny i tylko jedna uzasadnia trwałe oznaczenie:
            #   - brak odbiorcy w danych (zwykłe zlecenie bez konta i bez adresu w
            #     zamówieniu, paczka zbiorcza bez lidera z kontem) — sam się nie
            #     naprawi, więc bez znacznika kandydat wracałby w KAŻDYM kolejnym
            #     przebiegu, logując to samo ostrzeżenie i zajmując miejsce w porcji
            #     bezterminowo (zwłaszcza przy wyłączonym automacie, bo faza 2 nigdy
            #     go nie domknie);
            #   - globalny toggle notify_delivery_confirmation wyłączony przez
            #     admina — stan ODWRACALNY, obsłużony wyżej warunkiem wejścia do
            #     fazy, więc tutaj wystąpić już nie może;
            #   - prepare_email() oddał None, a build_* odfiltrowuje None-y. Odbiorca
            #     ISTNIEJE, tylko wiadomości nie udało się złożyć — przyczyna równie
            #     odwracalna jak wyłączony toggle, więc znacznik byłby cichą, trwałą
            #     utratą przypomnienia. Dokładnie tego unikamy niżej przy nieudanej
            #     WYSYŁCE, gdzie świadomie wybieramy powrót kandydata (i ryzyko
            #     duplikatu) zamiast cichej utraty.
            # Dlatego rozstrzygamy po tym, czy odbiorca w OGÓLE był, a nie po samej
            # pustej liście — i pytamy o to lokalnym `_jest_komu_przypomniec`, a nie
            # drugim wywołaniem _odbiorcy_dostawy (uzasadnienie w jego docstringu).
            bez_odbiorcy = []
            for sr in kandydaci:
                msgs = EmailManager.build_delivery_confirmation_message(sr)
                if msgs:
                    zadania.append((sr, msgs))
                elif _jest_komu_przypomniec(sr):
                    # Świadomie NIE nazywamy tu przyczyny: prepare_email() zwraca None
                    # po DOWOLNYM wyjątku w swoim try — obejmuje to render szablonu
                    # .html, ale też odczyt i doklejenie logo z dysku. Kategoryczne
                    # „błąd renderu" wysyłało diagnozę na produkcji w jedną, często
                    # niewłaściwą stronę; prawdziwy wyjątek jest w logu wyżej, pod
                    # „[EMAIL] Prepare FAILED".
                    current_app.logger.error(
                        f'Przypomnienie o dostawie {sr.request_number}: odbiorca '
                        f'jest, ale prepare_email nie oddał wiadomości (przyczyna '
                        f'w logu „[EMAIL] Prepare FAILED" — render szablonu albo '
                        f'doklejenie logo) — zlecenie zostaje nieoznaczone i wróci '
                        f'w kolejnym przebiegu')
                else:
                    bez_odbiorcy.append(sr)

            wiadomosci = [m for _, msgs in zadania for m in msgs]

            if dry_run:
                wynik['przypomnienia'] = len(zadania)
            else:
                # Znaczymy kandydatów bez odbiorcy NIEZALEŻNIE od tego, czy w tej
                # porcji poszła choć jedna prawdziwa wiadomość — inaczej porcja
                # złożona WYŁĄCZNIE z leaderless paczek zbiorczych (wiadomosci
                # puste) nigdy nie trafiłaby do commitu poniżej.
                for sr in bez_odbiorcy:
                    sr.delivery_reminder_sent_at = teraz

                if wiadomosci:
                    # Jedno połączenie SMTP na cały batch — Hostinger limituje AUTH
                    # per IP.
                    rezultaty = send_email_batch_sync(wiadomosci)
                    od = 0
                    for sr, msgs in zadania:
                        wyniki_zlecenia = rezultaty[od:od + len(msgs)]
                        od += len(msgs)
                        if not all(wyniki_zlecenia):
                            # Bez znacznika: nieudane przypomnienie wróci w kolejnym
                            # przebiegu. Przy paczce zbiorczej wraca CAŁE zlecenie, więc
                            # uczestnicy, do których mail doszedł, dostaną duplikat —
                            # świadomie wybieramy duplikat zamiast cichej, trwałej utraty
                            # przypomnienia dla tego jednego, u którego wysyłka padła.
                            current_app.logger.warning(
                                f'Przypomnienie o dostawie {sr.request_number}: '
                                f'{wyniki_zlecenia.count(False)} z {len(msgs)} maili nie '
                                f'poszło, zlecenie zostaje nieoznaczone')
                            continue
                        sr.delivery_reminder_sent_at = teraz
                        wynik['przypomnienia'] += 1
                        try:
                            PushManager.notify_delivery_confirmation(sr)
                        except Exception as err:
                            current_app.logger.error(
                                f'Push przypomnienia o dostawie {sr.request_number}: {err}')

                if bez_odbiorcy or wiadomosci:
                    db.session.commit()

        # === Faza 2: automatyczne domykanie ===
        if konfig['autocomplete_enabled']:
            # Porcja PODWÓJNA — oba budżety naraz, nie jeden zamiast drugiego.
            #
            # `.limit()` w SQL to twarda gwarancja, że jeden przebieg tknie najwyżej
            # N zleceń. Każde tknięcie to dostarcz_zlecenie() (zmiana statusu,
            # propagacja na źródła, kaskada na zamówienia, dopisanie do kolekcji,
            # commit) plus push, więc gwarancja musi obowiązywać także wtedy, gdy
            # zlecenia nie produkują ŻADNYCH wiadomości: admin wyłączył
            # notify_delivery_autoclosed albo nie ma odbiorcy z adresem. Sam licznik
            # wiadomości stoi wtedy w zerze, `break` nigdy nie strzela i pętla
            # przerabia całą zaległość — po backfillu ~1800 zleceń i tyleż pushy.
            #
            # Licznik wiadomości zostaje obok, bo sam `.limit()` też nie wystarcza:
            # paczka zbiorcza domykana automatem powiadamia WSZYSTKICH uczestników
            # (build_delivery_autoclosed_message), więc N zleceń to może być
            # wielokrotność N maili w jednym batchu SMTP (2 s odstępu między
            # wiadomościami). W fazie 1 wyżej ten drugi budżet nie ma sensu —
            # przypomnienie idzie wyłącznie do lidera.
            #
            # Kończy ten z dwóch budżetów, który wyczerpie się pierwszy.
            limit_wiadomosci = konfig['autocomplete_batch']
            zalegle = (
                _wyslane_wczesniej_niz(konfig['autocomplete_days'])
                # Dokładne odbicie strażnika w dostarcz_zlecenie() (wms_utils.py):
                # ten odrzuca KAŻDE zlecenie z ustawionym delivered_at, niezależnie
                # od statusu. Bez tego filtra porcja potrafi się zakleszczyć na zero:
                # stan „status wyslane + ustawione delivered_at" jest osiągalny
                # produkcyjnie (paczka zwrócona i nadana ponownie —
                # ship_shipping_request() przepuszcza status 'dostarczone' i NIE zeruje
                # delivered_at; albo admin cofający status przez PUT), a delivered_at
                # nie jest w całym repo nigdzie zerowane, więc taki bloker wraca
                # w KAŻDYM przebiegu. Kolejka idzie shipped_at ASC, czyli blokery
                # osiadają na czele i degradują porcję na stałe — przy ich liczbie
                # równej `autocomplete_batch` automat staje całkowicie i cicho,
                # z jedyną linią INFO „Pominięto…" w logu.
                # W fazie 1 tego filtra NIE MA i być go tam nie powinno: paczce
                # nadanej ponownie przypomnienie o potwierdzeniu odbioru należy się
                # normalnie.
                .filter(ShippingRequest.delivered_at.is_(None))
                .order_by(ShippingRequest.shipped_at.asc())
                .limit(konfig['autocomplete_batch'])
                .all()
            )

            if dry_run:
                # Podgląd ma pokazywać dokładnie to, co zrobiłby realny przebieg —
                # inaczej krok bezpieczeństwa z instrukcji wdrożenia („najpierw
                # --dry-run na zaległości") kłamie, a to jedyne, po co on istnieje.
                # Stąd ten sam budżet wiadomości co niżej i ta sama odpowiedź na
                # pytanie „ile maili": zero przy wyłączonym notify_delivery_autoclosed
                # i tylko uczestnicy z adresem. Wcześniej podgląd liczył wszystkich
                # uczestników i ignorował przełącznik, więc pokazywał mniej zleceń,
                # niż realny przebieg by domknął.
                #
                # NIE wołamy tu ani dostarcz_zlecenie() (realna zmiana stanu zlecenia
                # — niedopuszczalna w podglądzie), ani build_delivery_autoclosed_message()
                # (render szablonu Jinja woła url_for(_external=True), a dry-run
                # wywołany z testu może nie mieć kontekstu żądania) — liczbę adresatów
                # da się policzyć bez renderowania czegokolwiek.
                #
                # Że podgląd zlicza KAŻDY wiersz porcji, a realny przebieg pomija te,
                # na których dostarcz_zlecenie() rzuca — to była dziura w tym parytecie
                # do czasu, aż zapytanie wyżej dostało filtr `delivered_at IS NULL`.
                # Dziś oba wyjątki strażnika są w tej porcji nieosiągalne: status
                # 'dostarczone' odcina filtr statusu, delivered_at — nowy filtr,
                # a is_consolidated_source — filtr consolidated_into_id. Zdejmij
                # którykolwiek z nich i parytet znika razem z nim.
                # Zostaje jedna, wąska rozbieżność, świadomie nie zasypana: tutaj
                # liczymy ADRESATÓW, a realny przebieg — wiadomości, które faktycznie
                # powstały (prepare_email oddaje None i taka wypada z listy). Przy
                # awarii składania maila realny przebieg zmieści się więc w porcji
                # szerzej niż podgląd obiecał, nigdy odwrotnie.
                maile_wlaczone = EmailManager.is_email_enabled('notify_delivery_autoclosed')
                lacznie_wiadomosci = 0
                for sr in zalegle:
                    if lacznie_wiadomosci >= limit_wiadomosci:
                        break
                    wynik['domkniete'] += 1
                    if maile_wlaczone:
                        lacznie_wiadomosci += _ilu_adresatow_domkniecia(sr)
            else:
                wiadomosci, zlecenia_domkniete = [], []
                lacznie_wiadomosci = 0
                for sr in zalegle:
                    if lacznie_wiadomosci >= limit_wiadomosci:
                        break
                    try:
                        # powiadom=False: maile budujemy sami i wysyłamy JEDNYM
                        # połączeniem SMTP. Pętla po notify_* otworzyłaby tyle sesji
                        # SMTP, ile zleceń w porcji.
                        dostarcz_zlecenie(sr, source='auto', powiadom=False)
                    except (ZlecenieJuzDostarczone, ZlecenieZrodloweNieDomykane) as err:
                        current_app.logger.info(f'Pominięto {sr.request_number}: {err}')
                        continue
                    wynik['domkniete'] += 1
                    # Lista, nie pojedyncza wiadomość — paczka zbiorcza ma po jednym
                    # mailu na uczestnika. `zlecenia_domkniete` trzyma numer zlecenia
                    # per wiadomość, żeby log nieudanych wysyłek dalej się zgadzał.
                    msgs = EmailManager.build_delivery_autoclosed_message(sr)
                    wiadomosci.extend(msgs)
                    zlecenia_domkniete.extend([sr] * len(msgs))
                    lacznie_wiadomosci += len(msgs)
                    try:
                        PushManager.notify_delivery_autoclosed(sr)
                    except Exception as err:
                        current_app.logger.error(
                            f'Push o domknięciu {sr.request_number}: {err}')

                if wiadomosci:
                    # dostarcz_zlecenie() już zacommitował domknięcie zlecenia —
                    # nieudany mail nie cofa statusu, a zlecenie w nim raz domknięte
                    # nigdy nie wróci do żadnej fazy (nie jest już 'wyslane'). Bez tego
                    # logu nieudana wysyłka byłaby cichą, trwałą utratą powiadomienia,
                    # o której nikt by się nie dowiedział.
                    rezultaty = send_email_batch_sync(wiadomosci)
                    nieudane = [
                        sr.request_number
                        for sr, ok in zip(zlecenia_domkniete, rezultaty)
                        if not ok
                    ]
                    if nieudane:
                        current_app.logger.warning(
                            'Mail o automatycznym domknięciu NIE wysłany dla: '
                            + ', '.join(nieudane))
    finally:
        # W trybie dry_run żadna z faz powyżej nie commituje — jedyna pending zmiana
        # to flush z backfillu. Rollback ją cofa, więc --dry-run faktycznie niczego
        # w bazie nie zmienia, mimo że backfill musiał zostać policzony, żeby liczby
        # były prawdziwe. W try/finally (dług #3): gwarancja obowiązuje także wtedy,
        # gdy któraś z faz powyżej rzuci wyjątkiem, a nie tylko na szczęśliwej ścieżce.
        if dry_run:
            db.session.rollback()

    return wynik


def register_cli_commands(app):
    """Rejestruje komendy CLI (do użycia z cron)"""

    import click
    import functools
    from flask import current_app

    def _with_request_context(fn):
        """Owija CLI command w test_request_context, żeby url_for(_external=True) działał poza HTTP requestem."""
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            base_url = os.getenv('APP_BASE_URL', 'https://thunderorders.cloud')
            with current_app.test_request_context(base_url=base_url):
                return fn(*args, **kwargs)
        return wrapper

    @app.cli.command('check-payment-reminders')
    @_with_request_context
    @click.option('--dry-run', is_flag=True, help='Tylko wyświetl, nie wysyłaj')
    def check_payment_reminders(dry_run):
        """Sprawdza i wysyła przypomnienia o płatnościach (uruchamiany co godzinę przez cron)."""
        from modules.orders.models import Order
        from modules.offers.models import OfferPage
        from modules.offers.reminder_models import PaymentReminderConfig, PaymentReminderLog
        from modules.orders.payment_overdue_service import STAGE_DEFINITIONS
        from modules.auth.models import Settings
        from utils.email_manager import EmailManager
        from utils.push_manager import PushManager
        from utils.activity_logger import log_activity
        from datetime import timedelta

        now = utcnow()
        sent_count = 0
        pending_reminders = []

        rules = PaymentReminderConfig.query.filter_by(enabled=True).all()
        click.echo(f"Aktywnych reguł: {len(rules)}")

        # Zamówienia anulowane i te po stronie zwrotów nie mają czego zapłacić —
        # ponaglenie o wpłatę byłoby dla klienta mylące, a przy zwrocie wręcz
        # odwrotne do stanu faktycznego (to my jesteśmy mu winni pieniądze).
        from utils.offer_closure import CLOSED_ORDER_STATUSES

        active_orders = Order.query.filter(~Order.status.in_(CLOSED_ORDER_STATUSES)).all()

        for order in active_orders:
            for stage, definition in STAGE_DEFINITIONS.items():
                if not definition['applies'](order):
                    continue

                status = definition['status'](order)
                if status not in ('none', 'rejected'):
                    continue

                amount = definition['amount'](order)
                if not amount or amount <= 0:
                    continue

                deadline = definition['deadline'](order)

                for rule in rules:
                    if rule.reminder_type == 'before_deadline':
                        if deadline is None:
                            continue
                        # Po terminie „X godzin przed terminem” nie ma sensu — klient
                        # dostałby „zostało kilka godzin” o terminie, który już minął
                        # (np. po ponownym włączeniu reguły albo późnym ustawieniu terminu).
                        if deadline <= now:
                            continue
                        trigger_time = deadline - timedelta(hours=rule.hours)
                    elif rule.reminder_type == 'after_order_placed':
                        if stage != 'product':
                            continue  # after_order_placed dotyczy tylko etapu produktu
                        if order.order_type not in ('on_hand', 'pre_order'):
                            continue  # jak przed rozszerzeniem crona — 'exclusive' (strona
                            # sprzedaży) nie ma tu wchodzić: bez zamkniętej sprzedaży i bez
                            # ustalonego terminu klient i tak nie może jeszcze zapłacić
                        trigger_time = order.created_at + timedelta(hours=rule.hours)
                    else:
                        continue

                    if trigger_time > now:
                        continue

                    already_sent = PaymentReminderLog.query.filter_by(
                        order_id=order.id, config_id=rule.id, stage=stage
                    ).first()
                    if already_sent:
                        continue

                    pending_reminders.append({
                        'order': order,
                        'config_id': rule.id,
                        'hours': rule.hours,
                        'stage': stage,
                        'payment_deadline': deadline,
                        'reminder_context': rule.reminder_type,
                        'activity_value': f"Wysłano przypomnienie ({definition['label']}, {rule.hours}h, {rule.reminder_type})",
                        'echo': f"  Wysłano: {order.order_number} ({definition['label']}, {rule.hours}h)",
                        'dry_echo': f"  [DRY RUN] {order.order_number} <- {definition['label']}, {rule.hours}h ({rule.reminder_type})",
                    })

        # Jedno zamówienie + jeden etap = najwyżej JEDEN mail na przebieg cronu.
        # Gdy kilka reguł przypada naraz (np. po naprawie pre-orderów zaległe 8h i 24h,
        # albo termin ustawiony tuż przed czasem — 24h, 5h i 2h jednocześnie), klientka
        # dostaje tylko najpilniejsze, a pozostałe reguły zapisujemy jako wysłane razem z nim.
        def _pilnosc(p):
            if p['reminder_context'] == 'before_deadline':
                return (0, p['hours'])        # najbliżej terminu = najmniej godzin
            return (1, -p['hours'])           # po złożeniu: najpóźniejsza reguła

        grupy = {}
        for p in pending_reminders:
            grupy.setdefault((p['order'].id, p['stage']), []).append(p)
        pending_reminders = []
        for grupa in grupy.values():
            grupa.sort(key=_pilnosc)
            glowne = grupa[0]
            glowne['config_ids'] = [p['config_id'] for p in grupa]
            pending_reminders.append(glowne)

        if dry_run:
            for p in pending_reminders:
                click.echo(p['dry_echo'])
                sent_count += 1

        # Wyślij zebrane przypomnienia JEDNYM połączeniem SMTP (jeden AUTH).
        # Push/log/PaymentReminderLog rejestrujemy DOPIERO po faktycznej wysyłce maila —
        # dzięki temu nieudane przypomnienie zostanie ponowione w kolejnym przebiegu cronu.
        if pending_reminders and not dry_run:
            from utils.email_sender import send_email_batch_sync

            messages = []
            valid = []
            for p in pending_reminders:
                msg = EmailManager.build_payment_reminder_message(
                    p['order'],
                    stage=p['stage'],
                    payment_deadline=p['payment_deadline'],
                    reminder_context=p['reminder_context']
                )
                if msg is None:
                    continue
                messages.append(msg)
                valid.append(p)

            results = send_email_batch_sync(messages)

            for p, ok in zip(valid, results):
                if not ok:
                    continue
                order = p['order']
                PushManager.notify_payment_reminder(order, payment_deadline=p['payment_deadline'])
                for config_id in p['config_ids']:
                    db.session.add(PaymentReminderLog(
                        order_id=order.id, config_id=config_id, stage=p['stage']
                    ))
                log_activity(
                    action='payment_reminder_sent',
                    entity_type='order',
                    entity_id=order.id,
                    new_value=p['activity_value']
                )
                sent_count += 1
                click.echo(p['echo'])

        # Sprawdź przekroczone deadline'y (bez zmian — dotyczy tylko OfferPage/E1,
        # to osobna funkcja: powiadomienie ADMINA, nie klienta)
        exceeded_pages = OfferPage.query.filter(
            OfferPage.payment_deadline.isnot(None),
            OfferPage.payment_deadline < now,
            OfferPage.is_fully_closed == True
        ).all()

        exceeded_count = 0
        exceeded_orders_by_page = {}

        for page in exceeded_pages:
            orders = Order.query.filter(
                Order.offer_page_id == page.id,
                Order.status != 'anulowane'
            ).all()
            for order in orders:
                if order.product_payment_status not in ('none', 'rejected'):
                    continue
                # Dopłata za rzecz dołożoną po terminie to nie przekroczony termin.
                if order.stage_1_paid > 0:
                    continue

                already_notified = PaymentReminderLog.query.filter_by(
                    order_id=order.id, config_id=None, reminder_type='deadline_exceeded'
                ).first()
                if already_notified:
                    continue

                if not dry_run:
                    db.session.add(PaymentReminderLog(
                        order_id=order.id, config_id=None, reminder_type='deadline_exceeded'
                    ))
                    log_activity(
                        action='payment_deadline_exceeded',
                        entity_type='order',
                        entity_id=order.id,
                        new_value='Przekroczono termin płatności — powiadomiono administrację'
                    )

                if page.id not in exceeded_orders_by_page:
                    exceeded_orders_by_page[page.id] = {'page': page, 'orders': []}
                exceeded_orders_by_page[page.id]['orders'].append(order)
                exceeded_count += 1

        if exceeded_orders_by_page and not dry_run:
            for page_data in exceeded_orders_by_page.values():
                EmailManager.notify_admin_deadline_exceeded(
                    page_data['page'], page_data['orders']
                )

        if exceeded_count > 0:
            click.echo(f"  Przekroczone deadline: {exceeded_count} zamówień")

        # Commit
        if not dry_run:
            db.session.commit()

            def set_setting(key, value):
                setting = Settings.query.filter_by(key=key).first()
                if setting:
                    setting.value = str(value)
                else:
                    setting = Settings(key=key, value=str(value), type='string')
                    db.session.add(setting)

            set_setting('payment_reminder_last_check', to_pl(now).strftime('%d/%m/%Y %H:%M'))
            set_setting('payment_reminder_last_count', str(sent_count))
            db.session.commit()

        click.echo(f"\nGotowe. Wysłano przypomnień: {sent_count}, Przekroczone deadline: {exceeded_count}")

    @app.cli.command('check-delivery-confirmations')
    @_with_request_context
    @click.option('--dry-run', is_flag=True, help='Tylko wyświetl, nie zmieniaj i nie wysyłaj')
    def check_delivery_confirmations(dry_run):
        """Przypomnienia o potwierdzeniu odbioru i automatyczne domykanie (co godzinę)."""
        wynik = _przetworz_dostawy(dry_run=dry_run)
        prefiks = '[DRY RUN] ' if dry_run else ''

        # Backfill liczymy (i w --dry-run pokazujemy) ZAWSZE — inaczej --dry-run
        # przed pierwszym uruchomieniem crona zawsze pokazałby 0/0 dla historii
        # sprzed wdrożenia (ona z definicji ma shipped_at puste), co uśpiłoby
        # czujność przy ocenie skali zaległości i wielkości porcji.
        backfill = wynik.get('backfill') or {}
        if any(backfill.values()):
            click.echo(
                f"{prefiks}Uzupełniono shipped_at: z logu {backfill.get('z_logu', 0)}, "
                f"z przesyłek {backfill.get('z_przesylek', 0)}, "
                f"z updated_at {backfill.get('z_updated_at', 0)}")

        click.echo(f"{prefiks}Przypomnienia: {wynik['przypomnienia']}")
        click.echo(f"{prefiks}Domknięte automatycznie: {wynik['domkniete']}")

    @app.cli.command('backfill-set-numbers')
    @click.option('--dry-run', is_flag=True, help='Tylko wyświetl bez zapisywania')
    def backfill_set_numbers(dry_run):
        """Uzupełnia set_number i set_section_id dla istniejących zamówień ze stron sprzedaży."""
        from modules.orders.models import Order, OrderItem
        from modules.offers.models import OfferSection, OfferPage
        from sqlalchemy import func as sql_func

        pages = OfferPage.query.all()
        total_updated = 0

        for page in pages:
            set_sections = OfferSection.query.filter_by(
                offer_page_id=page.id, section_type='set'
            ).all()
            if not set_sections:
                continue

            # Build product → set info mapping
            product_set_info = {}
            for sec in set_sections:
                for set_item in sec.set_items:
                    qps = set_item.quantity_per_set or 1
                    for prod in set_item.get_products():
                        product_set_info[prod.id] = {'section_id': sec.id, 'quantity_per_set': qps}

            if not product_set_info:
                continue

            # Get all orders for this page chronologically
            orders = Order.query.filter_by(
                offer_page_id=page.id
            ).filter(Order.status != 'anulowane').order_by(Order.created_at.asc()).all()

            # Track cumulative ordered quantities
            cumulative = {}  # product_id → total ordered so far

            for order in orders:
                for item in order.items:
                    if item.product_id not in product_set_info:
                        continue

                    info = product_set_info[item.product_id]
                    qps = info['quantity_per_set']
                    prev = cumulative.get(item.product_id, 0)
                    set_num = (prev // qps) + 1 if qps > 0 else 1

                    if item.set_number != set_num or item.set_section_id != info['section_id']:
                        if not dry_run:
                            item.set_number = set_num
                            item.set_section_id = info['section_id']
                        total_updated += 1
                        click.echo(f"  {order.order_number} | {item.product_name} → Set {set_num}")

                    cumulative[item.product_id] = prev + item.quantity

            if not dry_run:
                db.session.commit()

        click.echo(f"\n{'[DRY RUN] ' if dry_run else ''}Zaktualizowano: {total_updated} pozycji")

    @app.cli.command('reconcile-gratis-blocked-statuses')
    @click.option('--dry-run', is_flag=True, help='Tylko wyswietl, bez zapisywania i bez maili/push')
    def reconcile_gratis_blocked_statuses(dry_run):
        """Jednorazowa naprawa zaleglosci sprzed poprawki z 2026-09-19: gratisowa pozycja
        (is_bonus=True) w jednym zamowieniu byla tez odejmowana ze wspolnej puli dostarczonych
        sztuk, wiec zjadala towar nalezny innemu zamowieniu tego samego produktu i to drugie
        zamowienie nigdy nie dostawalo kolejnego statusu mimo dotarcia platnej sztuki.

        Przelicza od nowa cala kaskade (dostarczone_proxy -> w_drodze_polska -> urzad_celny ->
        dostarczone_gom) juz naprawiona logika _apply_coverage_status_update, etap po etapie,
        commitujac kazdy etap osobno zeby ewentualny blad pozniejszego etapu nie cofnal juz
        wyslanych maili o wczesniejszym etapie.
        """
        from modules.products.routes import (
            _update_client_orders_if_fully_delivered,
            _update_client_orders_on_polska_ordered,
            _update_client_orders_on_customs,
            _update_client_orders_on_gom_delivery,
        )
        from modules.orders.models import Order

        notify = not dry_run
        tracked = Order.query.filter(Order.status.in_(
            ['nowe', 'oczekujace', 'dostarczone_proxy', 'w_drodze_polska', 'urzad_celny']
        )).all()
        before_status = {o.id: o.status for o in tracked}

        stages = [
            lambda: _update_client_orders_if_fully_delivered('proxy', notify=notify),
            lambda: _update_client_orders_if_fully_delivered('polska', notify=notify),
            lambda: _update_client_orders_on_polska_ordered(notify=notify),
            lambda: _update_client_orders_on_customs(notify=notify),
            lambda: _update_client_orders_on_gom_delivery(notify=notify),
        ]
        # base_url jawnie ustawiony - bez tego url_for() w szablonie maila/push wewnatrz
        # notify_status_change rzuca RuntimeError (brak request contextu w 'flask' CLI)
        # albo (gdyby ktos uzyl golego test_request_context()) buduje linki na
        # "http://localhost/...", bo appka nie ma skonfigurowanego SERVER_NAME.
        with app.test_request_context(base_url='https://thunderorders.cloud'):
            for stage in stages:
                stage()
                if dry_run:
                    db.session.flush()
                else:
                    db.session.commit()

        changed = [
            (o.order_number, before_status[o.id], o.status)
            for o in tracked if o.status != before_status[o.id]
        ]

        if dry_run:
            db.session.rollback()

        click.echo(f"{'[DRY RUN] ' if dry_run else ''}Zmienionych zamowien: {len(changed)}")
        for number, old, new in changed:
            click.echo(f"  {number}: {old} -> {new}")

    def _czas_pl_z_cli(ctx, param, value):
        """Opcja CLI z czasem polskim 'RRRR-MM-DD GG:MM:SS' -> aware UTC (kolumny UTCDateTime)."""
        try:
            return parse_pl_input(value, '%Y-%m-%d %H:%M:%S')
        except ValueError:
            raise click.BadParameter(f'oczekiwano czasu polskiego "RRRR-MM-DD GG:MM:SS", jest {value!r}')

    @app.cli.command('resend-reconcile-notifications')
    @click.option('--dry-run', is_flag=True, help='Tylko wyswietl, bez wysylki')
    @click.option('--since', default=None, callback=_czas_pl_z_cli,
                  help='Dolna granica czasu ActivityLog (czas polski), np. "2026-09-19 15:39:00"')
    @click.option('--until', default=None, callback=_czas_pl_z_cli,
                  help='Gorna granica czasu ActivityLog (czas polski), np. "2026-09-19 15:41:00"')
    @click.option('--only-orders', default=None, help='Numery zamowien po przecinku (np. EX/1631,EX/1637) - do ponowienia tylko tych, ktore wczesniej sie nie udaly')
    @click.option('--delay', default=0.0, type=float, help='Sekundy odstepu miedzy wysylkami (unika rate-limitu SMTP przy duzej paczce)')
    def resend_reconcile_notifications(dry_run, since, until, only_orders, delay):
        """Jednorazowa naprawa: reconcile-gratis-blocked-statuses wywolane z 'flask' CLI
        nie ma kontekstu zadania HTTP, wiec url_for() w szablonie maila/push rzucal
        RuntimeError ('Working outside of request context' / brak SERVER_NAME) -
        EmailManager i PushManager polykaly ten blad, wiec log mowil "wyslano", a
        klienci nie dostali nic. Statusy zamowien sa juz poprawnie zapisane w bazie
        (to nie jest cofane) - ta komenda tylko wysyla zalegle powiadomienia, po
        jednym na zamowienie (od statusu SPRZED calego przeliczenia do aktualnego,
        pomijajac posrednie etapy zeby nie zasypac klienta kilkoma mailami naraz).
        """
        from modules.admin.models import ActivityLog
        from modules.orders.models import Order, OrderStatus
        from utils.email_manager import EmailManager
        from utils.push_manager import PushManager
        import json as _json
        import time

        query = ActivityLog.query.filter(
            ActivityLog.action == 'order_status_auto_updated',
            ActivityLog.entity_type == 'order',
        )
        if since:
            query = query.filter(ActivityLog.created_at >= since)
        if until:
            query = query.filter(ActivityLog.created_at <= until)
        logs = query.order_by(ActivityLog.created_at.asc()).all()

        first_old_status = {}
        for log in logs:
            if log.entity_id not in first_old_status:
                first_old_status[log.entity_id] = _json.loads(log.old_value)['status']

        status_names = {s.slug: s.name for s in OrderStatus.query.all()}

        wanted_numbers = None
        if only_orders:
            wanted_numbers = {n.strip() for n in only_orders.split(',') if n.strip()}

        sent = 0
        skipped = 0
        # base_url jawnie ustawiony - bez tego test_request_context() domyslnie
        # buduje linki na "http://localhost/...", bo appka nie ma skonfigurowanego
        # SERVER_NAME (normalne requesty HTTP nie tego potrzebuja, biora Host z requestu).
        with app.test_request_context(base_url='https://thunderorders.cloud'):
            for order_id, old_slug in first_old_status.items():
                order = db.session.get(Order, order_id)
                if not order or not order.customer_email:
                    skipped += 1
                    continue
                if wanted_numbers is not None and order.order_number not in wanted_numbers:
                    continue
                old_display = status_names.get(old_slug, old_slug)
                new_display = order.status_display_name
                if dry_run:
                    click.echo(f"  {order.order_number}: {old_display} -> {new_display}")
                    continue
                if delay and sent > 0:
                    time.sleep(delay)
                try:
                    EmailManager.notify_status_change(order, old_display, new_display)
                    PushManager.notify_status_change(order, old_display, new_display)
                    sent += 1
                except Exception as e:
                    click.echo(f"  BLAD {order.order_number}: {e}")
                    skipped += 1

        click.echo(
            f"{'[DRY RUN] ' if dry_run else ''}Zamowien do powiadomienia: {len(first_old_status)}, "
            f"wyslano: {sent}, pominieto: {skipped}"
        )

    @app.cli.command('refresh-rates')
    def refresh_rates():
        """Odświeża kursy walut KRW i USD z NBP API (do użycia z cron)."""
        from utils.currency import fetch_nbp_rate, cache_rate
        from modules.auth.models import Settings

        click.echo('Pobieranie kursów walut z NBP API...')

        updated = {}
        for currency in ('KRW', 'USD'):
            try:
                rate = fetch_nbp_rate(currency)
                cache_rate(currency, rate)
                updated[currency] = rate
                click.echo(f'  {currency} → PLN: {rate}')
            except Exception as e:
                click.echo(f'  BŁĄD {currency}: {e}')

        if updated:
            now = datetime.now(tz=POLAND_TZ).strftime('%Y-%m-%d %H:%M:%S')
            Settings.set_value('warehouse_currency_last_update', now, type='string')
            Settings.set_value('warehouse_currency_last_update_source', 'auto-cron', type='string')
            db.session.commit()
            click.echo(f'\nGotowe. Zaktualizowano {len(updated)} kurs(y) o {now}')
        else:
            click.echo('\nNie udało się pobrać żadnego kursu.')

    @app.cli.group()
    def achievements():
        """Achievement management commands."""
        pass

    @achievements.command('seed')
    def seed_command():
        """Seed all achievements into the database."""
        from modules.achievements.seed import seed_achievements
        created, updated = seed_achievements()
        click.echo(f'Achievements seeded: {created} created, {updated} updated.')

    @achievements.command('check-daily')
    def check_daily_command():
        """Run daily cron checks for time-based achievements."""
        from modules.achievements.services import AchievementService
        service = AchievementService()
        results = service.run_daily_checks()
        click.echo(f'Daily check complete: {results["unlocked"]} new unlocks, stats updated.')

    # ============================================
    # PUPILE (tamagotchi) — cron co godzinę: 10 * * * *
    # ============================================
    @app.cli.group()
    def pets():
        """Pupile: zadania cron (powiadomienia, porządki)."""
        pass

    @pets.command('tick')
    @_with_request_context
    @click.option('--dry-run', is_flag=True, help='Tylko wypisz koszyki, nic nie zapisuj i nie wysyłaj')
    def pets_tick(dry_run):
        """Przebieg powiadomień o pupilach: zbiorczy push + mail per użytkownik, raz na epizod."""
        from modules.pets.notifications import run_tick
        wynik = run_tick(dry_run=dry_run)
        if wynik.get('skipped_disabled'):
            click.echo('Funkcja pupili wyłączona (pets_enabled=false) — przebieg pominięty.')
            return
        if dry_run:
            click.echo(f'[DRY-RUN] Użytkowników z czymś do zgłoszenia: {wynik["users"]}')
            for email, tresc, mail in wynik['koszyki']:
                click.echo(f'  {email}: {tresc}' + (' [+mail]' if mail else ''))
            return
        click.echo(
            f'Użytkowników: {wynik["users"]}, pushe: {wynik["pushes"]}, '
            f'maile: {wynik["emails_sent"]}/{wynik["emails_prepared"]}, odejścia: {wynik["deaths"]}, '
            f'jajka gotowe: {wynik["eggs_ready"]}, miesięczne: {wynik["monthly"]}, '
            f'przypomnienia o ratunkowym: {wynik["rescue_reminders"]}, porządki: {wynik["pruned"]}, '
            f'błędy: {wynik["errors"]}'
        )
        if wynik['errors']:
            click.echo('UWAGA: część użytkowników pominięta przez wyjątek — szczegóły w logu aplikacji.')

    @pets.command('report')
    @click.option('--days', default=7, show_default=True, type=int, help='Okno raportu w dniach')
    def pets_report(days):
        """Metryki pupili: lejek, retencja, odejścia, reakcja na ostrzeżenia, push, ratunkowe (spec §3.7)."""
        from modules.pets.report import build_report, format_report
        click.echo(format_report(build_report(days)))

    @achievements.command('generate-share-icons')
    @click.option('--dry-run', is_flag=True, help='Tylko pokaż, czego brakuje.')
    @click.option('--force', is_flag=True, help='Nadpisz istniejące pliki @512.')
    def generate_share_icons(dry_run, force):
        """Douzupełnia brakujące {slug}@512.png na podstawie {slug}@256.png.

        Panel admina do 09.2026 zapisywał wyłącznie 256 px, a obrazek do
        udostępniania w social mediach (share.py) szuka @512 — 22 odznaki
        miały przez to puste kółko na grafice do udostępnienia.
        """
        import os
        from PIL import Image
        from modules.achievements.models import Achievement

        katalog = os.path.join(app.static_folder, 'uploads', 'achievements')
        if not os.path.isdir(katalog):
            click.echo(f'Brak katalogu {katalog}')
            return

        utworzone, pominiete, bez_zrodla = 0, 0, []
        for slug, in db.session.query(Achievement.slug).order_by(Achievement.slug):
            zrodlo = os.path.join(katalog, f'{slug}@256.png')
            cel = os.path.join(katalog, f'{slug}@512.png')
            if not os.path.isfile(zrodlo):
                bez_zrodla.append(slug)
                continue
            if os.path.isfile(cel) and not force:
                pominiete += 1
                continue
            if dry_run:
                click.echo(f'  [dry-run] utworzyłbym {slug}@512.png')
                utworzone += 1
                continue
            obraz = Image.open(zrodlo).convert('RGBA').resize((512, 512), Image.LANCZOS)
            tmp = os.path.join(katalog, f'.{slug}@512.tmp.png')
            obraz.save(tmp, 'PNG', optimize=True)
            os.replace(tmp, cel)          # podmiana atomowa, jak w panelu admina
            utworzone += 1

        click.echo(f'Utworzone: {utworzone}, pominięte (już były): {pominiete}')
        if bez_zrodla:
            click.echo(f'Bez pliku @256 (nic do przeskalowania): {", ".join(bez_zrodla)}')

        # Pliki bez odpowiadającej odznaki — zwykle literówka w slugu.
        slugi = {s for s, in db.session.query(Achievement.slug)}
        sieroty = sorted(
            p for p in os.listdir(katalog)
            if p.endswith('@256.png') and p[:-len('@256.png')] not in slugi
        )
        if sieroty:
            click.echo(f'Pliki bez odznaki w bazie (do ręcznego usunięcia): {", ".join(sieroty)}')

    @achievements.command('backfill')
    def backfill_command():
        """One-time retroactive check — unlock achievements for existing users."""
        from modules.achievements.services import AchievementService
        service = AchievementService()
        results = service.backfill_all()
        click.echo(f'Backfill complete: {results["unlocked"]} achievements unlocked for {results["users"]} users.')
        pominiete = results.get('pominiete') or {}
        if pominiete:
            click.echo(f'Pominięto {len(pominiete)} odznak, których nie da się policzyć wstecz:')
            for slug, powod in sorted(pominiete.items()):
                click.echo(f'  - {slug}: {powod}')

    @app.cli.command('process-account-deletions')
    @click.option('--dry-run', is_flag=True, help='Tylko wyświetl konta do anonimizacji, nie wykonuj')
    def process_account_deletions(dry_run):
        """Anonimizuje konta z żądaniem usunięcia starszym niż 30 dni (RODO art. 17)."""
        from modules.auth.models import User
        from datetime import datetime, timedelta

        cutoff = utcnow() - timedelta(days=30)

        pending = User.query.filter(
            User.deletion_requested_at.isnot(None),
            User.deletion_requested_at < cutoff,
            ~User.email.endswith('@thunderorders.local')
        ).all()

        click.echo(f'Znaleziono {len(pending)} kont do anonimizacji (cooling period > 30 dni)')

        if not pending:
            click.echo('Brak kont do przetworzenia.')
            return

        for user in pending:
            click.echo(f'  #{user.id} — żądanie z {to_pl(user.deletion_requested_at).strftime("%d.%m.%Y")}', nl=False)
            if dry_run:
                click.echo(' [DRY RUN — pominięto]')
            else:
                try:
                    user.anonymize()
                    db.session.commit()
                    click.echo(' — zanonimizowano')
                except Exception as e:
                    db.session.rollback()
                    click.echo(f' — BŁĄD: {e}')

        click.echo(f'\nGotowe.')

    @app.cli.command('send-registration-reminders')
    @click.option('--dry-run', is_flag=True, help='Tylko wyświetl, nie wysyłaj')
    @click.option('--hours', default=24, help='Wyślij po N godzinach od rejestracji (domyślnie 24)')
    def send_registration_reminders(dry_run, hours):
        """Wysyła jednorazowe przypomnienie do użytkowników, którzy nie dokończyli rejestracji."""
        from modules.auth.models import User
        from utils.email_sender import send_email
        from datetime import timedelta

        now = utcnow()
        cutoff = now - timedelta(hours=hours)

        # Użytkownicy z niekompletnym profilem, zarejestrowani > N godzin temu, bez wysłanego przypomnienia
        users = User.query.filter(
            User.profile_completed == False,
            User.is_active == True,
            User.created_at < cutoff,
            User.registration_reminder_sent_at.is_(None)
        ).all()

        click.echo(f'Znaleziono {len(users)} użytkowników do przypomnienia')

        if not users:
            return

        sent = 0
        for user in users:
            email_verified = user.email_verified
            user_name = user.first_name or None

            base_url = app.config.get('BASE_URL', 'https://thunderorders.cloud')
            login_url = f'{base_url}/auth/login'

            if not email_verified:
                message = 'Zauważyliśmy, że Twoja rejestracja nie została dokończona. Zaloguj się, żeby zweryfikować email i uzupełnić profil.'
                action_text = 'Zaloguj się'
                action_url = login_url
            else:
                message = 'Twoje konto jest prawie gotowe! Zaloguj się, żeby uzupełnić dane i zacząć korzystać z ThunderOrders.'
                action_text = 'Dokończ rejestrację'
                action_url = login_url

            click.echo(f'  #{user.id} {user.email} (verified={email_verified})', nl=False)

            if dry_run:
                click.echo(' [DRY RUN]')
            else:
                try:
                    send_email(
                        to=user.email,
                        subject='Dokończ rejestrację - ThunderOrders',
                        template='registration_reminder',
                        user_name=user_name,
                        message=message,
                        action_text=action_text,
                        action_url=action_url
                    )
                    user.registration_reminder_sent_at = now
                    db.session.commit()
                    sent += 1
                    click.echo(' — wysłano')
                except Exception as e:
                    db.session.rollback()
                    click.echo(f' — BŁĄD: {e}')

        click.echo(f'\nWysłano {sent}/{len(users)} przypomnień.')

    @app.cli.command('cleanup-payment-proofs')
    @click.option('--days', default=30, help='Usuwaj pliki starsze niż N dni od zatwierdzenia')
    @click.option('--dry-run', is_flag=True, help='Tylko wyświetl pliki do usunięcia, nie usuwaj')
    def cleanup_payment_proofs(days, dry_run):
        """Usuwa pliki potwierdzeń płatności zatwierdzonych ponad N dni temu (domyślnie 30)."""
        import os
        from modules.orders.models import PaymentConfirmation
        from datetime import timedelta

        cutoff = utcnow() - timedelta(days=days)
        upload_folder = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            'uploads', 'payment_confirmations'
        )

        confirmations = PaymentConfirmation.query.filter(
            PaymentConfirmation.status == 'approved',
            PaymentConfirmation.updated_at < cutoff,
            PaymentConfirmation.proof_file.isnot(None)
        ).all()

        click.echo(f'Znaleziono {len(confirmations)} potwierdzeń starszych niż {days} dni')

        deleted_count = 0
        skipped_count = 0
        freed_bytes = 0

        for pc in confirmations:
            filepath = os.path.join(upload_folder, pc.proof_file)

            if not os.path.exists(filepath):
                skipped_count += 1
                continue

            file_size = os.path.getsize(filepath)

            if dry_run:
                click.echo(f'  [DRY RUN] {pc.proof_file} ({file_size / 1024:.1f} KB) — zamówienie #{pc.order_id}')
                deleted_count += 1
                freed_bytes += file_size
                continue

            try:
                os.remove(filepath)
                pc.proof_file = None
                deleted_count += 1
                freed_bytes += file_size
            except OSError as e:
                click.echo(f'  BŁĄD: {pc.proof_file} — {e}')
                skipped_count += 1

        if not dry_run:
            db.session.commit()

        prefix = '[DRY RUN] ' if dry_run else ''
        click.echo(f'\n{prefix}Gotowe. Usunięto: {deleted_count} plików ({freed_bytes / 1024 / 1024:.2f} MB), '
                   f'Pominięto: {skipped_count}')


    @app.cli.command('reprocess-ocr')
    @click.option('--dry-run', is_flag=True, help='Tylko wyświetl potwierdzenia do przetworzenia, nie uruchamiaj OCR')
    @click.option('--all', 'reprocess_all', is_flag=True, help='Przetwórz WSZYSTKIE potwierdzenia (nie tylko score=0/NULL)')
    def reprocess_ocr(dry_run, reprocess_all):
        """Ponownie przetwarza OCR dla potwierdzeń płatności z wynikiem 0% lub NULL."""
        import json as _json
        from modules.orders.models import PaymentConfirmation, Order
        from modules.payments.models import PaymentMethod
        from utils.ocr_verifier import verify_payment_proof, TESSERACT_AVAILABLE

        if not TESSERACT_AVAILABLE:
            click.echo('BŁĄD: Tesseract OCR nie jest dostępny. Zainstaluj: apt install tesseract-ocr tesseract-ocr-pol')
            return

        upload_folder = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            'uploads', 'payment_confirmations'
        )

        # Znajdź potwierdzenia do przetworzenia
        query = PaymentConfirmation.query.filter(
            PaymentConfirmation.proof_file.isnot(None)
        )
        if not reprocess_all:
            query = query.filter(
                db.or_(
                    PaymentConfirmation.ocr_score.is_(None),
                    PaymentConfirmation.ocr_score == 0
                )
            )

        confirmations = query.all()
        click.echo(f'Znaleziono {len(confirmations)} potwierdzeń do przetworzenia')

        if not confirmations:
            return

        # Grupuj po proof_file (jeden plik może mieć wiele confirmation records)
        by_file = {}
        for conf in confirmations:
            if conf.proof_file not in by_file:
                by_file[conf.proof_file] = []
            by_file[conf.proof_file].append(conf)

        # Wszystkie aktywne metody płatności (do fallback)
        all_methods = PaymentMethod.get_active()

        processed = 0
        skipped = 0
        errors = 0

        for filename, confs in by_file.items():
            filepath = os.path.join(upload_folder, filename)

            if not os.path.exists(filepath):
                click.echo(f'  POMINIĘTO: {filename} — plik nie istnieje')
                skipped += len(confs)
                continue

            # Zbierz dane do weryfikacji z pierwszego confirmation
            first_conf = confs[0]
            order = first_conf.order

            # Zbierz numery zamówień powiązane z tym plikiem
            order_numbers = list(set(c.order.order_number for c in confs if c.order))

            # Oblicz łączną oczekiwaną kwotę
            total_expected = sum(c.amount for c in confs if c.amount)

            # Metoda płatności
            pm_obj = first_conf.payment_method

            if dry_run:
                click.echo(f'  [DRY RUN] {filename} — {len(confs)} rekord(ów), '
                           f'zamówienia: {", ".join(order_numbers)}, '
                           f'kwota: {total_expected} PLN')
                processed += len(confs)
                continue

            # Uruchom OCR
            try:
                result = verify_payment_proof(
                    filepath=filepath,
                    expected_amount=total_expected,
                    order_numbers=order_numbers,
                    payment_method=pm_obj,
                    all_payment_methods=all_methods
                )

                score = result.get('score')
                details_json = _json.dumps(result.get('details', {}), ensure_ascii=False)

                for conf in confs:
                    conf.ocr_score = score
                    conf.ocr_details = details_json

                processed += len(confs)

                # Podgląd wyniku
                raw_preview = result.get('details', {}).get('raw_text_preview', '')[:80]
                click.echo(f'  OK: {filename} — score: {score}%, '
                           f'zamówienia: {", ".join(order_numbers)}, '
                           f'tekst: "{raw_preview}..."')

            except Exception as e:
                click.echo(f'  BŁĄD: {filename} — {e}')
                errors += len(confs)

        if not dry_run:
            db.session.commit()

        prefix = '[DRY RUN] ' if dry_run else ''
        click.echo(f'\n{prefix}Gotowe. Przetworzono: {processed}, Pominięto: {skipped}, Błędów: {errors}')


    @app.cli.command('audit-offer-images')
    @click.option('--clear-db', is_flag=True,
                  help='Wyzeruj set_image w bazie dla rekordów wskazujących na nieistniejący plik')
    def audit_offer_images(clear_db):
        """Sprawdza spójność OfferSection.set_image — wykrywa "ghost paths" (rekord w bazie, brak pliku na dysku)."""
        from modules.offers.models import OfferSection, OfferPage

        sections = OfferSection.query.filter(OfferSection.set_image.isnot(None)).all()
        click.echo(f'Sprawdzam {len(sections)} sekcji z ustawionym set_image...\n')

        ok = []
        ghosts = []
        for section in sections:
            file_path = os.path.join(app.static_folder, section.set_image)
            if os.path.exists(file_path) and os.path.getsize(file_path) > 0:
                ok.append(section)
            else:
                ghosts.append(section)

        click.echo(f'OK: {len(ok)} pliki istnieją')
        click.echo(f'GHOST: {len(ghosts)} rekordów wskazuje na brakujący plik\n')

        if ghosts:
            click.echo('Lista ghost paths:')
            click.echo('-' * 100)
            for section in ghosts:
                page = db.session.get(OfferPage, section.offer_page_id)
                page_name = page.name if page else '?'
                click.echo(f'  section_id={section.id:>5}  page="{page_name}"  '
                           f'type={section.section_type}  path={section.set_image}')
            click.echo('-' * 100)

            if clear_db:
                for section in ghosts:
                    section.set_image = None
                db.session.commit()
                click.echo(f'\nWyzerowano set_image dla {len(ghosts)} rekordów. '
                           'Adminowie mogą ponownie wgrać obrazki przez page builder.')
            else:
                click.echo('\nUruchom z --clear-db aby wyzerować set_image w bazie '
                           '(po tym admin musi ponownie wgrać obrazki).')


def register_error_handlers(app):
    """Rejestruje handlery dla błędów HTTP"""

    @app.errorhandler(403)
    def forbidden(error):
        # Żądania z panelu lecą fetch-em z Content-Type: application/json i czytają
        # odpowiedź przez res.json(). Strona HTML wywracała je w bloku catch, więc
        # brak uprawnień docierał do użytkownika jako „Błąd połączenia". Klucze
        # `success` i `message` — te same, których szuka front przy każdej akcji.
        if request.is_json or request.path.startswith('/api/mobile/'):
            return jsonify({
                'success': False,
                'message': 'Nie masz uprawnień do tej operacji.',
            }), 403
        return render_template('errors/403.html'), 403

    @app.errorhandler(404)
    def page_not_found(error):
        if request.path.startswith('/api/mobile/'):
            return jsonify({'success': False, 'error': {
                'code': 'not_found', 'message': 'Nie znaleziono zasobu.'}}), 404
        return render_template('errors/404.html'), 404

    @app.errorhandler(429)
    def too_many_requests(error):
        if request.path.startswith('/api/mobile/'):
            return jsonify({'success': False, 'error': {
                'code': 'rate_limited',
                'message': 'Zbyt wiele żądań. Spróbuj ponownie za chwilę.',
            }}), 429
        return render_template('errors/429.html'), 429

    @app.errorhandler(500)
    def internal_server_error(error):
        db.session.rollback()  # Rollback na wypadek błędu bazy danych
        if request.path.startswith('/api/mobile/'):
            return jsonify({'success': False, 'error': {
                'code': 'server_error', 'message': 'Wewnętrzny błąd serwera.'}}), 500
        return render_template('errors/500.html'), 500

    @app.after_request
    def sanitize_error_responses(response):
        """
        W produkcji ukrywa szczegóły błędów w JSON responses (500).
        Zapobiega wyciekowi informacji o systemie (ścieżki, SQL, stack trace).
        W development zostawia szczegóły dla debugowania.
        """
        if app.debug or response.status_code < 500:
            return response
        if response.content_type and 'application/json' in response.content_type:
            try:
                import json
                data = json.loads(response.get_data(as_text=True))
                changed = False
                for key in ('error', 'message'):
                    if key in data and isinstance(data[key], str):
                        # Loguj oryginalny błąd
                        original = data[key]
                        if original and original not in ('Wystąpił błąd serwera.', 'Wystąpił błąd.'):
                            app.logger.error(f'API error (sanitized): {original}')
                            data[key] = 'Wystąpił błąd serwera.'
                            changed = True
                if changed:
                    response.set_data(json.dumps(data, ensure_ascii=False))
            except (ValueError, TypeError):
                pass
        return response


def register_context_processors(app):
    """
    Rejestruje context processors
    Zmienne/funkcje dostępne globalnie we wszystkich templates
    """

    @app.context_processor
    def override_url_for():
        """Cache-busting: dodaje ?v=<mtime> do URL-i plików statycznych"""
        return dict(url_for=dated_url_for)

    def dated_url_for(endpoint, **values):
        if endpoint == 'static':
            filename = values.get('filename', '')
            if filename:
                file_path = os.path.join(app.static_folder, filename)
                try:
                    values['v'] = int(os.path.getmtime(file_path))
                except OSError:
                    pass
        return flask_url_for(endpoint, **values)

    @app.context_processor
    def inject_ga_pending_event():
        """
        Jednorazowy event GA4 (np. login / sign_up) ustawiony po stronie serwera
        przy redirectach (POST→redirect). Zdejmowany z sesji przy renderze następnej
        strony i emitowany w components/ga4_head.html.
        """
        from flask import session
        return {'ga_pending_event': session.pop('ga_pending_event', None)}

    @app.context_processor
    def inject_globals():
        """Wstrzykuje zmienne globalne do wszystkich szablonów"""
        from modules.payments.models import PaymentMethod

        def get_active_payment_methods():
            """Pomocnicza funkcja do pobierania aktywnych metod płatności"""
            return PaymentMethod.get_active()

        def _pets_enabled():
            """Pozycja „Moje pupile" w nawigacji tylko dla tych, którzy widzą funkcję (inaczej 404)."""
            try:
                from flask_login import current_user
                from modules.pets.config import pets_feature_for
                return pets_feature_for(current_user)
            except Exception:   # noqa: BLE001 — np. render poza żądaniem (maile z CLI)
                return False

        from flask import g
        return {
            'app_name': 'ThunderOrders',
            'app_version': '1.0.0-MVP',
            'get_active_payment_methods': get_active_payment_methods,
            'maintenance_mode': getattr(g, 'maintenance_mode', False),
            'pets_enabled': _pets_enabled(),
            # Miasta z podpowiedzi przy godzinach (tz-tooltip.js) — funkcja, żeby zapytanie
            # szło tylko tam, gdzie szablon bazowy wypisuje listę na <body>
            'get_display_timezones': get_display_timezones,
        }

    # Opcje selektora „ile na stronie" — jedno źródło prawdy z backendem.
    # Jako global Jinja, a NIE context processor: components/_pagination.html
    # jest importowane bez `with context`, więc makro nie widziałoby kontekstu
    # szablonu i selektor wyszedłby pusty.
    from utils.pagination import PER_PAGE_CHOICES
    app.jinja_env.globals['per_page_choices'] = PER_PAGE_CHOICES


def register_template_filters(app):
    """
    Rejestruje filtry Jinja2 do użycia w szablonach
    """

    @app.template_filter('sanitize_html')
    def sanitize_html_filter(value):
        """
        Sanityzuje HTML — zostawia bezpieczne tagi, usuwa skrypty i eventy.
        Użycie: {{ content|sanitize_html|safe }}
        """
        if not value:
            return ''
        import bleach
        allowed_tags = [
            'p', 'br', 'strong', 'em', 'b', 'i', 'u', 's', 'a',
            'ul', 'ol', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
            'span', 'div', 'img', 'blockquote', 'hr', 'table', 'thead',
            'tbody', 'tr', 'th', 'td', 'pre', 'code', 'sup', 'sub',
        ]
        allowed_attrs = {
            'a': ['href', 'title', 'target', 'rel'],
            'img': ['src', 'alt', 'width', 'height', 'style'],
            'span': ['style', 'class'],
            'div': ['style', 'class'],
            'p': ['style', 'class'],
            'td': ['style', 'class', 'colspan', 'rowspan'],
            'th': ['style', 'class', 'colspan', 'rowspan'],
            'table': ['style', 'class'],
        }
        from bleach.css_sanitizer import CSSSanitizer
        css_sanitizer = CSSSanitizer(allowed_css_properties=[
            'color', 'background-color', 'font-size', 'font-weight', 'font-style',
            'text-align', 'text-decoration', 'padding', 'margin', 'border',
            'width', 'height', 'max-width', 'max-height', 'display',
        ])
        return bleach.clean(value, tags=allowed_tags, attributes=allowed_attrs,
                            css_sanitizer=css_sanitizer, strip=True)

    def _strftime_pl(dt, fmt):
        """Chwila -> tekst w czasie polskim. Sama data (`date`) bez zmian - nie ma strefy.

        Naiwny datetime to błąd (`ValueError` z `to_pl`) - w kodzie czas jest zawsze aware UTC.
        """
        if dt is None:
            return ''
        if isinstance(dt, datetime):
            dt = to_pl(dt)
        return dt.strftime(fmt)

    @app.template_filter('format_datetime')
    def format_datetime_filter(dt, fmt='%Y-%m-%d %H:%M'):
        """
        Formatuje chwilę (aware UTC) w czasie polskim.
        Użycie: {{ date|format_datetime }} lub {{ date|format_datetime('%d.%m.%Y %H:%M') }}
        """
        return _strftime_pl(dt, fmt)

    @app.template_filter('format_date')
    def format_date_filter(dt, fmt='%Y-%m-%d'):
        """
        Formatuje tylko datę - dla chwili datę polską, dla `date` samą datę.
        Użycie: {{ date|format_date }} lub {{ date|format_date('%d.%m.%Y') }}
        """
        return _strftime_pl(dt, fmt)

    @app.template_filter('format_time')
    def format_time_filter(dt, fmt='%H:%M'):
        """
        Formatuje tylko godzinę w czasie polskim.
        Użycie: {{ date|format_time }} lub {{ date|format_time('%H:%M:%S') }}
        """
        return _strftime_pl(dt, fmt)

    @app.template_filter('pl_time')
    def pl_time_filter(dt, fmt='%d.%m.%Y, %H:%M'):
        """
        Godzina w czasie polskim w `<time>` z chwilą UTC — tz-tooltip.js dokleja do niej
        podpowiedź z godziną w miastach z ustawień (`display_timezones`). Bez JS zostaje
        sam czas polski. Tylko dla wartości z godziną; same daty idą przez format_date.
        Użycie: {{ order.created_at|pl_time }} lub {{ page.ends_at|pl_time('%H:%M') }}
        """
        if dt is None:
            return ''
        if not isinstance(dt, datetime):    # sama data nie ma godziny ani strefy
            return _strftime_pl(dt, fmt)
        return Markup('<time datetime="{}" class="tz-time">{}</time>').format(
            iso_utc(dt), _strftime_pl(dt, fmt))

    @app.template_filter('iso_utc')
    def iso_utc_filter(dt):
        """
        Chwila dla JS: ISO w UTC z `Z` (np. 2026-10-30T19:00:00Z). Przeglądarka w każdej
        strefie odczyta ją poprawnie (`Date.parse`); wyświetlanie przez `formatPlDateTime`.
        Użycie: data-target="{{ page.starts_at|iso_utc }}" lub {{ page.ends_at|iso_utc|tojson }}
        """
        return iso_utc(dt)

    @app.template_filter('format_datetime_local')
    def format_datetime_local_filter(dt):
        """
        Formatuje datetime dla input type="datetime-local" — w czasie polskim,
        bo admin zawsze wpisuje czas polski (zapis czyta pole przez parse_pl_input).
        Naiwny datetime to błąd (ValueError).
        Użycie: {{ date|format_datetime_local }}
        """
        return format_pl_input(dt)

    @app.template_filter('format_currency')
    def format_currency_filter(value, currency='PLN', decimals=2):
        """
        Formatuje kwotę jako walutę.
        Użycie:
            {{ amount|format_currency }}                  # 1 000,00 PLN
            {{ amount|format_currency('USD') }}           # 1 000,00 USD
            {{ amount|format_currency('KRW', 0) }}        # 1 000 KRW (bez miejsc dziesiętnych)
        """
        if value is None:
            zero = '0' if decimals == 0 else '0,' + '0' * decimals
            return f'{zero} {currency}'

        # Konwertuj do float jeśli potrzeba
        try:
            value = float(value)
        except (ValueError, TypeError):
            zero = '0' if decimals == 0 else '0,' + '0' * decimals
            return f'{zero} {currency}'

        # Formatuj z przecinkiem jako separator dziesiętny (polski standard)
        if decimals == 0:
            formatted = f"{value:,.0f}".replace(',', ' ')
        else:
            formatted = f"{value:,.{decimals}f}".replace(',', ' ').replace('.', ',')

        return f"{formatted} {currency}"

    @app.template_filter('reject_key')
    def reject_key_filter(d, key):
        """
        Zwraca kopię słownika bez podanego klucza.
        Użycie: {{ request.args|reject_key('status') }}
        """
        if not isinstance(d, dict):
            # Dla ImmutableMultiDict (request.args)
            result = {}
            for k in d.keys():
                if k != key:
                    # Pobierz wszystkie wartości dla klucza (dla multi-value)
                    values = d.getlist(k)
                    if len(values) == 1:
                        result[k] = values[0]
                    else:
                        result[k] = values
            return result
        return {k: v for k, v in d.items() if k != key}

    @app.template_filter('reject_status')
    def reject_status_filter(d, status_to_remove):
        """
        Usuwa pojedynczą wartość statusu z listy statusów w request.args.
        Użycie: {{ request.args|reject_status('nowe') }}
        """
        result = {}
        for k in d.keys():
            values = d.getlist(k)
            if k == 'status':
                # Filtruj listę statusów, usuwając wskazany
                filtered = [v for v in values if v != status_to_remove]
                if filtered:
                    if len(filtered) == 1:
                        result[k] = filtered[0]
                    else:
                        result[k] = filtered
            else:
                if len(values) == 1:
                    result[k] = values[0]
                else:
                    result[k] = values
        return result

    @app.template_filter('tojson_prizes')
    def tojson_prizes_filter(prizes):
        """
        Serializuje listę ContestPrize do JSON dla inicjalizacji JS na stronie edycji.
        Format: [{"name": null|str, "quantity": int, "items": [{"product_id": int, "quantity": int, "_name": str, "_img": str|null}]}]
        Użycie: {{ contest.prizes|tojson_prizes }}
        """
        import json as _json
        result = []
        for p in prizes:
            items = []
            for it in p.items:
                img = None
                if it.product and it.product.primary_image:
                    img = '/static/uploads/products/compressed/' + it.product.primary_image.filename
                items.append({
                    'product_id': it.product_id,
                    'quantity': it.quantity,
                    '_name': it.product.name if it.product else '',
                    '_img': img,
                })
            result.append({
                'name': p.name,
                'quantity': p.quantity,
                'items': items,
            })
        return _json.dumps(result, ensure_ascii=False)

    @app.template_filter('tojson_excluded')
    def tojson_excluded_filter(entries):
        """
        Serializuje listę ContestExcludedUser do JSON dla inicjalizacji JS na stronie edycji.
        Format: [{"id": int, "name": str, "email": str}]
        Użycie: {{ contest.excluded_entries|tojson_excluded }}
        """
        import json as _json
        result = []
        for e in entries:
            u = e.user
            if not u:
                continue
            name = ((u.first_name or '') + ' ' + (u.last_name or '')).strip() or u.email
            result.append({'id': u.id, 'name': name, 'email': u.email})
        return _json.dumps(result, ensure_ascii=False)


# Uruchomienie aplikacji (tylko dla development)
if __name__ == '__main__':
    app = create_app()
    socketio.run(app, host='0.0.0.0', port=5001, debug=True,
                 allow_unsafe_werkzeug=True)
