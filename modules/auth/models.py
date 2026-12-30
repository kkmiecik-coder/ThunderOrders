"""
Auth Module - User Model
Model użytkownika z metodami autentykacji
"""

from datetime import date, timedelta
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
import hashlib
import hmac
import secrets

# Import db z extensions.py (unika circular import)
from extensions import db
from utils.timeutil import UTCDateTime, pl_today, utcnow


# Granica bufora migracyjnego przy przejściu z UTC na czas polski w liczeniu
# serii logowań. Używane WYŁĄCZNIE w User.update_login_streak: wpisy z datą
# WCZEŚNIEJSZĄ niż ta pochodzą ze starego kodu i mogą być o dobę przesunięte.
#
# Data z zapasem względem planowanego pushu (21.09.2026). Ustawienie jej ZA
# PÓŹNO jest niegroźne — bufor ratuje wyłącznie lukę dokładnie dwóch dni, a przy
# rekordzie serii 40 dni i jednej osobie z serią >= 7 koszt ewentualnej pomyłki
# jest zerowy. Ustawienie ZA WCZEŚNIE (przed pushem) wyłącza bufor i komuś
# zeruje serię bezpowrotnie, bo historii logowań nie ma. Stąd zapas w tę stronę.
DATA_WDROZENIA_STREAK_LOKALNY = date(2026, 9, 25)


class User(UserMixin, db.Model):
    """
    Model użytkownika
    Tabela: users
    """
    __tablename__ = 'users'

    # Primary Key
    id = db.Column(db.Integer, primary_key=True)

    # Basic Info
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=True)  # nullable for OAuth users
    first_name = db.Column(db.String(100), nullable=True)
    last_name = db.Column(db.String(100), nullable=True)

    # OAuth Provider IDs
    google_id = db.Column(db.String(255), unique=True, nullable=True, index=True)
    facebook_id = db.Column(db.String(255), unique=True, nullable=True, index=True)

    # Role & Permissions
    role = db.Column(
        db.Enum('admin', 'mod', 'client', name='user_roles'),
        default='client',
        nullable=False,
        index=True
    )

    # Contact
    phone = db.Column(db.String(20), nullable=True)

    # Status
    is_active = db.Column(db.Boolean, default=True)
    email_verified = db.Column(db.Boolean, default=False)
    profile_completed = db.Column(db.Boolean, default=False, nullable=False)

    # Deactivation (by admin)
    deactivation_reason = db.Column(db.Text)
    deactivated_at = db.Column(UTCDateTime)
    deactivated_by = db.Column(db.Integer, db.ForeignKey('users.id'))
    deletion_requested_at = db.Column(
        UTCDateTime,
        nullable=True,
        comment='Data żądania usunięcia konta (RODO art. 17). Po 30 dniach dane zostaną zanonimizowane.'
    )

    # Verification & Reset Tokens (legacy - kept for backward compatibility)
    email_verification_token = db.Column(db.String(255), index=True)
    password_reset_token = db.Column(db.String(255), index=True)
    password_reset_expires = db.Column(UTCDateTime)
    # Kiedy wysłano ostatni link resetu (web) — cooldown, by ponowne kliknięcie
    # „wyślij" nie podmieniało tokenu (i nie unieważniało linku z pierwszego maila).
    password_reset_sent_at = db.Column(UTCDateTime, nullable=True)
    # Kiedy hasło zostało ZMIENIONE (nie pierwsze ustawienie). NULL = nie zmieniane od
    # wdrożenia odcisków sesji — tylko wtedy akceptujemy stare sesje bez odcisku.
    password_changed_at = db.Column(UTCDateTime, nullable=True)

    # New 6-digit code verification system
    email_verification_code = db.Column(db.String(6))
    email_verification_code_expires = db.Column(UTCDateTime)
    email_verification_code_sent_at = db.Column(UTCDateTime)
    email_verification_attempts = db.Column(db.Integer, default=0)
    email_verification_locked_until = db.Column(UTCDateTime)
    verification_session_token = db.Column(db.String(64), index=True)

    # Password reset 6-digit code system (mobile API) — odrębny od linkowego web-flow
    # (password_reset_token) i od weryfikacji e-mail, by uniknąć kolizji semantyki.
    password_reset_code = db.Column(db.String(6))
    password_reset_code_expires = db.Column(UTCDateTime)
    password_reset_code_sent_at = db.Column(UTCDateTime)
    password_reset_attempts = db.Column(db.Integer, default=0)
    password_reset_locked_until = db.Column(UTCDateTime)

    # Timestamps
    last_login = db.Column(UTCDateTime)
    login_count = db.Column(db.Integer, default=0, nullable=False)

    # Login streak (for achievements)
    login_streak = db.Column(db.Integer, default=0)
    last_login_date = db.Column(db.Date, nullable=True)

    # User Preferences
    dark_mode_enabled = db.Column(db.Boolean, default=False)
    sidebar_collapsed = db.Column(db.Boolean, default=False)
    has_seen_tour = db.Column(db.Boolean, default=False)

    # Privacy & Analytics
    analytics_consent = db.Column(
        db.Boolean,
        default=None,
        nullable=True,
        comment='Zgoda na cookies analityczne (Google Analytics). NULL=nie podjęto decyzji, TRUE=zgoda, FALSE=odmowa'
    )
    analytics_consent_date = db.Column(
        UTCDateTime,
        nullable=True,
        comment='Data ostatniej zmiany zgody analitycznej (do ponownego pytania po 14 dniach od odmowy)'
    )
    marketing_consent = db.Column(
        db.Boolean,
        default=False,
        nullable=False,
        server_default='0',
        comment='Zgoda na komunikację marketingową (nowe dropy, back-in-stock, broadcasty). Wymagana przez RODO.'
    )

    # Avatar
    avatar_id = db.Column(db.Integer, db.ForeignKey('avatars.id'), index=True)

    # Registration reminder
    registration_reminder_sent_at = db.Column(UTCDateTime, nullable=True)

    created_at = db.Column(UTCDateTime, default=utcnow)
    updated_at = db.Column(
        UTCDateTime,
        default=utcnow,
        onupdate=utcnow
    )

    # Relationships
    avatar = db.relationship('Avatar', backref='users', foreign_keys=[avatar_id])
    orders = db.relationship('Order', back_populates='user', foreign_keys='Order.user_id', lazy='dynamic')
    order_comments = db.relationship('OrderComment', back_populates='user', lazy='dynamic')
    shipping_addresses = db.relationship('ShippingAddress', back_populates='user', lazy='dynamic', cascade='all, delete-orphan', passive_deletes=True)
    # activity_logs = db.relationship('ActivityLog', backref='user', lazy='dynamic')

    def __repr__(self):
        return f'<User {self.email}>'

    # ============================================
    # Password Methods
    # ============================================

    def set_password(self, password):
        """
        Hashuje i zapisuje hasło

        Args:
            password (str): Hasło w plain text
        """
        # Zmiana (a nie pierwsze ustawienie) hasła kończy wszystkie sesje sprzed niej —
        # także stare sesje bez odcisku hasła (patrz password_fingerprint / get_id).
        if self.password_hash:
            self.password_changed_at = utcnow()
        # Użyj pbkdf2:sha256 dla kompatybilności z Python 3.9
        self.password_hash = generate_password_hash(password, method='pbkdf2:sha256')

    def password_fingerprint(self):
        """Krótki skrót hasha hasła — osadzany w sesji webowej, ciasteczku „zapamiętaj mnie"
        i tokenach mobilnych. Zmiana hasła zmienia odcisk, więc unieważnia je wszystkie."""
        return hashlib.sha256((self.password_hash or '').encode()).hexdigest()[:16]

    def check_password(self, password):
        """
        Sprawdza czy hasło jest poprawne

        Args:
            password (str): Hasło do sprawdzenia

        Returns:
            bool: True jeśli hasło poprawne
        """
        if not self.password_hash:
            return False
        return check_password_hash(self.password_hash, password)

    # ============================================
    # Login Streak
    # ============================================

    def update_login_streak(self):
        """Update login streak on login. Call after login_user()."""
        from datetime import timedelta
        # Czas POLSKI, nie serwerowy. Serwer chodzi w UTC, więc data serwera
        # przełączał dobę o 01:00/02:00 czasu polskiego — logowanie tuż po
        # północy lądowało pod datą dnia poprzedniego i seria stawała w miejscu
        # albo zerowała się mimo codziennych wizyt.
        today = pl_today()

        if self.last_login_date == today:
            return  # Already logged in today

        wczoraj = today - timedelta(days=1)
        ciagla = self.last_login_date == wczoraj

        # Bufor przejścia UTC → czas polski. W bazie leżą daty zapisane starym
        # kodem (data serwera = UTC), więc dla logowań z okna 22:00–24:00 UTC
        # zapisana data jest o dobę wstecz względem nowego „dziś". Bez tego
        # takiemu użytkownikowi pierwsze logowanie po wdrożeniu pokazałoby lukę
        # dwóch dni i wyzerowało serię — bezpowrotnie, bo historii logowań nie ma.
        # Warunek WYGASA SAM: dotyczy wyłącznie wpisów starszych niż wdrożenie.
        if (not ciagla
                and self.last_login_date == today - timedelta(days=2)
                and self.last_login_date < DATA_WDROZENIA_STREAK_LOKALNY):
            ciagla = True

        self.login_streak = (self.login_streak or 0) + 1 if ciagla else 1
        self.last_login_date = today
        db.session.commit()

    # ============================================
    # Token Generation Methods
    # ============================================

    def generate_verification_token(self):
        """
        Generuje token weryfikacji emaila

        Returns:
            str: Unikalny token
        """
        self.email_verification_token = secrets.token_urlsafe(32)
        return self.email_verification_token

    def generate_password_reset_token(self, expires_in=3600):
        """
        Generuje token resetu hasła

        Args:
            expires_in (int): Czas wygaśnięcia w sekundach (default: 1h)

        Returns:
            str: Unikalny token
        """
        self.password_reset_token = secrets.token_urlsafe(32)
        self.password_reset_expires = utcnow() + timedelta(seconds=expires_in)
        self.password_reset_sent_at = utcnow()
        return self.password_reset_token

    def can_resend_password_reset_link(self, cooldown=60):
        """Czy można wysłać nowy link resetu (cooldown jak w kodzie mobilnym: 60 s)."""
        if not self.password_reset_token or not self.password_reset_sent_at:
            return True
        return (utcnow() - self.password_reset_sent_at).total_seconds() >= cooldown

    def verify_password_reset_token(self, token):
        """
        Sprawdza czy token resetu hasła jest ważny

        Args:
            token (str): Token do sprawdzenia

        Returns:
            bool: True jeśli token ważny i nie wygasł
        """
        if self.password_reset_token != token:
            return False

        if self.password_reset_expires and utcnow() > self.password_reset_expires:
            return False

        return True

    def clear_password_reset_token(self):
        """Czyści token resetu hasła po użyciu"""
        self.password_reset_token = None
        self.password_reset_expires = None

    # ============================================
    # Email Verification Methods (6-digit code system)
    # ============================================

    @staticmethod
    def _losowy_kod():
        """6-cyfrowy kod wysyłany mailem."""
        return f'{secrets.randbelow(10 ** 6):06d}'

    def _odswiez_licznik_prob(self, przedrostek):
        """Zeruje licznik pomyłek przed nowym kodem, ale tylko gdy ma to sens.

        Pomyłki liczą się razem dla kolejnych kodów. Od nowa liczymy, gdy blokada
        już minęła albo gdy poprzedni kod wysłano ponad dobę temu.
        """
        self._zakoncz_miniona_blokade(przedrostek)
        if getattr(self, f'{przedrostek}_locked_until'):
            return
        wyslany = getattr(self, f'{przedrostek}_code_sent_at')
        if not wyslany or utcnow() - wyslany > timedelta(days=1):
            setattr(self, f'{przedrostek}_attempts', 0)

    def _zakoncz_miniona_blokade(self, przedrostek):
        """Po upływie blokady klient znów ma pełną liczbę prób."""
        blokada = getattr(self, f'{przedrostek}_locked_until')
        if blokada and utcnow() >= blokada:
            setattr(self, f'{przedrostek}_attempts', 0)
            setattr(self, f'{przedrostek}_locked_until', None)

    def generate_verification_code(self):
        """
        Generuje 6-cyfrowy kod weryfikacyjny i token sesji.
        Kod ważny przez 24h.

        Returns:
            tuple: (code, session_token)
        """
        self._odswiez_licznik_prob('email_verification')

        # Generuj 6-cyfrowy kod
        self.email_verification_code = self._losowy_kod()

        # Ustaw czas wygaśnięcia (24h)
        self.email_verification_code_expires = utcnow() + timedelta(hours=24)

        # Zapisz czas wysłania (do cooldown 60s)
        self.email_verification_code_sent_at = utcnow()

        # Generuj token sesji weryfikacji
        self.verification_session_token = secrets.token_urlsafe(32)

        return self.email_verification_code, self.verification_session_token

    def verify_code(self, code):
        """
        Weryfikuje podany kod. Obsługuje blokadę po 5 nieudanych próbach.

        Args:
            code (str): 6-cyfrowy kod do weryfikacji

        Returns:
            tuple: (success: bool, error_message: str|None)
        """
        # Sprawdź czy weryfikacja nie jest zablokowana
        if self.is_verification_locked():
            remaining = (self.email_verification_locked_until - utcnow()).seconds // 60
            return False, f'Weryfikacja zablokowana. Spróbuj ponownie za {remaining + 1} minut.'

        self._zakoncz_miniona_blokade('email_verification')

        # Sprawdź czy kod nie wygasł
        if not self.email_verification_code_expires or utcnow() > self.email_verification_code_expires:
            return False, 'Kod weryfikacyjny wygasł. Wyślij nowy kod.'

        # Sprawdź kod
        if self.email_verification_code != code:
            self.email_verification_attempts = (self.email_verification_attempts or 0) + 1

            # Blokada po 5 próbach
            if self.email_verification_attempts >= 5:
                self.email_verification_locked_until = utcnow() + timedelta(minutes=15)
                return False, 'Zbyt wiele nieudanych prób. Weryfikacja zablokowana na 15 minut.'

            remaining = 5 - self.email_verification_attempts
            return False, f'Niepoprawny kod. Pozostało prób: {remaining}.'

        # Kod poprawny - weryfikuj email
        self.verify_email()
        return True, None

    def verify_email(self):
        """Oznacza email jako zweryfikowany i czyści dane weryfikacji"""
        self.email_verified = True
        # Wyczyść stary system tokenów
        self.email_verification_token = None
        # Wyczyść nowy system kodów
        self.email_verification_code = None
        self.email_verification_code_expires = None
        self.email_verification_code_sent_at = None
        self.email_verification_attempts = 0
        self.email_verification_locked_until = None
        self.verification_session_token = None

    def can_resend_code(self):
        """
        Sprawdza czy można wysłać nowy kod (cooldown 60s).

        Returns:
            tuple: (can_resend: bool, seconds_remaining: int)
        """
        if not self.email_verification_code_sent_at:
            return True, 0

        elapsed = (utcnow() - self.email_verification_code_sent_at).total_seconds()
        if elapsed >= 60:
            return True, 0

        return False, int(60 - elapsed)

    def resend_verification_code(self):
        """
        Generuje nowy kod weryfikacyjny (unieważnia poprzedni).
        Token sesji pozostaje ten sam.

        Returns:
            str: Nowy 6-cyfrowy kod lub None jeśli cooldown aktywny
        """
        can_resend, _ = self.can_resend_code()
        if not can_resend:
            return None

        self._odswiez_licznik_prob('email_verification')

        # Generuj nowy kod (unieważnia poprzedni)
        self.email_verification_code = self._losowy_kod()

        # Ustaw nowy czas wygaśnięcia (24h)
        self.email_verification_code_expires = utcnow() + timedelta(hours=24)

        # Zapisz czas wysłania
        self.email_verification_code_sent_at = utcnow()

        return self.email_verification_code

    def is_verification_locked(self):
        """
        Sprawdza czy weryfikacja jest zablokowana.

        Returns:
            bool: True jeśli zablokowana
        """
        if not self.email_verification_locked_until:
            return False

        return utcnow() < self.email_verification_locked_until

    # ============================================
    # Password Reset Code (mobile API)
    # ============================================

    def generate_password_reset_code(self):
        """
        Generuje 6-cyfrowy kod resetu hasła (unieważnia poprzedni). Kod ważny 15 min.

        Returns:
            str: 6-cyfrowy kod resetu.
        """
        self._odswiez_licznik_prob('password_reset')
        self.password_reset_code = self._losowy_kod()
        self.password_reset_code_expires = utcnow() + timedelta(minutes=15)
        self.password_reset_code_sent_at = utcnow()
        return self.password_reset_code

    def can_resend_password_reset_code(self):
        """
        Sprawdza czy można wysłać nowy kod resetu (cooldown 60s).

        Returns:
            tuple: (can_resend: bool, seconds_remaining: int)
        """
        if not self.password_reset_code_sent_at:
            return True, 0

        elapsed = (utcnow() - self.password_reset_code_sent_at).total_seconds()
        if elapsed >= 60:
            return True, 0

        return False, int(60 - elapsed)

    def is_password_reset_locked(self):
        """True jeśli reset hasła jest zablokowany po zbyt wielu nieudanych próbach."""
        if not self.password_reset_locked_until:
            return False

        return utcnow() < self.password_reset_locked_until

    def verify_password_reset_code(self, code):
        """
        Weryfikuje kod resetu. Blokada po 5 nieudanych próbach (15 min).
        Nie czyści kodu po sukcesie — wołający robi to po ustawieniu hasła.

        Args:
            code (str): 6-cyfrowy kod do weryfikacji.

        Returns:
            tuple: (success: bool, error_message: str|None)
        """
        if self.is_password_reset_locked():
            remaining = (self.password_reset_locked_until - utcnow()).seconds // 60
            return False, f'Zbyt wiele prób. Spróbuj ponownie za {remaining + 1} minut.'

        self._zakoncz_miniona_blokade('password_reset')

        if not self.password_reset_code or not self.password_reset_code_expires \
                or utcnow() > self.password_reset_code_expires:
            return False, 'Kod resetu wygasł lub jest nieprawidłowy. Wyślij nowy kod.'

        if self.password_reset_code != code:
            self.password_reset_attempts = (self.password_reset_attempts or 0) + 1
            if self.password_reset_attempts >= 5:
                self.password_reset_locked_until = utcnow() + timedelta(minutes=15)
                return False, 'Zbyt wiele nieudanych prób. Reset zablokowany na 15 minut.'
            remaining = 5 - self.password_reset_attempts
            return False, f'Niepoprawny kod. Pozostało prób: {remaining}.'

        return True, None

    def clear_password_reset_code(self):
        """Unieważnia kod resetu (po udanym resecie lub anulowaniu)."""
        self.password_reset_code = None
        self.password_reset_code_expires = None
        self.password_reset_code_sent_at = None
        self.password_reset_attempts = 0
        self.password_reset_locked_until = None

    @classmethod
    def get_by_verification_session_token(cls, token):
        """
        Znajduje użytkownika po tokenie sesji weryfikacji.

        Args:
            token (str): Token sesji weryfikacji

        Returns:
            User|None: Obiekt użytkownika lub None
        """
        return cls.query.filter_by(verification_session_token=token).first()

    # ============================================
    # Helper Methods
    # ============================================

    @property
    def should_show_cookie_banner(self):
        """Czy pokazać baner cookie: brak decyzji lub odmowa starsza niż 14 dni"""
        if self.analytics_consent is None:
            return True
        if self.analytics_consent is True:
            return False
        # Odmowa — sprawdź czy minęło 14 dni
        if self.analytics_consent_date:
            from datetime import timedelta
            return utcnow() - self.analytics_consent_date > timedelta(days=14)
        # Odmowa bez daty (stare dane) — pokaż baner
        return True

    @property
    def is_deletion_pending(self):
        """Czy konto czeka na usunięcie (w cooling period 30 dni)"""
        return self.deletion_requested_at is not None and not self.email.endswith('@thunderorders.local')

    @property
    def is_anonymized(self):
        """Czy konto zostało już zanonimizowane"""
        return self.email.endswith('@thunderorders.local')

    @property
    def deletion_ready(self):
        """Czy minęło 30 dni od żądania usunięcia i można anonimizować"""
        if not self.deletion_requested_at:
            return False
        from datetime import timedelta
        return utcnow() - self.deletion_requested_at > timedelta(days=30)

    @property
    def full_name(self):
        """Zwraca pełne imię i nazwisko (null-safe, fallback na email)"""
        first = self.first_name or ''
        last = self.last_name or ''
        name = f"{first} {last}".strip()
        return name if name else self.email

    @property
    def has_avatar(self):
        """Sprawdza czy użytkownik ma wybrany avatar"""
        return self.avatar_id is not None

    @property
    def avatar_url(self):
        """Zwraca URL avatara lub None jeśli nie ma"""
        if self.avatar:
            return self.avatar.url
        return None

    def is_admin(self):
        """Sprawdza czy użytkownik jest adminem"""
        return self.role == 'admin'

    def is_mod(self):
        """Sprawdza czy użytkownik jest moderatorem"""
        return self.role == 'mod'

    def is_client(self):
        """Sprawdza czy użytkownik jest klientem"""
        return self.role == 'client'

    def has_permission(self, permission):
        """
        Sprawdza czy użytkownik ma dane uprawnienie

        Args:
            permission (str): Nazwa uprawnienia ('admin', 'mod')

        Returns:
            bool: True jeśli ma uprawnienie
        """
        if permission == 'admin':
            return self.is_admin()
        elif permission == 'mod':
            return self.is_admin() or self.is_mod()
        return True

    def update_last_login(self):
        """Aktualizuje timestamp ostatniego logowania i inkrementuje licznik"""
        self.last_login = utcnow()
        self.login_count = (self.login_count or 0) + 1
        db.session.commit()

    def deactivate(self, reason, deactivated_by_user_id):
        """
        Dezaktywuje konto użytkownika

        Args:
            reason (str): Powód dezaktywacji
            deactivated_by_user_id (int): ID admina który dezaktywował
        """
        self.is_active = False
        self.deactivation_reason = reason
        self.deactivated_at = utcnow()
        self.deactivated_by = deactivated_by_user_id

    @property
    def moze_sam_przywrocic_konto(self):
        """Konto przywraca samodzielnie tylko ten, kto sam je wyłączył."""
        return not self.is_active and self.deactivated_by == self.id

    def potwierdz_email_przez_dostawce(self):
        """Google/Facebook potwierdził, że e-mail należy do tej osoby.

        Hasło ustawione przed potwierdzeniem e-maila przestaje działać; nowe można
        ustawić przez reset hasła. Zwraca True, gdy e-mail był dotąd niepotwierdzony.
        """
        if self.email_verified:
            return False
        self.verify_email()
        if self.password_hash:
            self.password_hash = None
            self.password_changed_at = utcnow()
        return True

    def reactivate(self):
        """Reaktywuje konto użytkownika"""
        self.is_active = True
        self.deactivation_reason = None
        self.deactivated_at = None
        self.deactivated_by = None
        self.deletion_requested_at = None

    def request_deletion(self):
        """
        Klient żąda usunięcia konta (RODO art. 17).
        Konto zostaje dezaktywowane z 30-dniowym cooling period.
        Po 30 dniach dane zostaną zanonimizowane.
        """
        self.is_active = False
        self.deletion_requested_at = utcnow()
        self.deactivated_at = utcnow()
        self.deactivated_by = self.id
        self.deactivation_reason = 'Żądanie usunięcia konta (RODO art. 17)'

    def anonymize(self):
        """
        Anonimizacja danych osobowych (RODO art. 17).
        Zamówienia zachowane (prawo rachunkowe), dane osobowe usunięte.
        """
        from modules.client.models import CollectionItem, CollectionItemImage
        from modules.notifications.models import Notification, PushSubscription, NotificationPreference
        from modules.achievements.models import UserAchievement
        import os

        user_id = self.id

        # 1. Anonimizacja PII w modelu User
        self.email = f'deleted_user_{user_id}@thunderorders.local'
        self.first_name = None
        self.last_name = None
        self.phone = None
        self.password_hash = None
        self.google_id = None
        self.facebook_id = None
        self.avatar_id = None
        self.analytics_consent = None
        self.analytics_consent_date = None
        self.marketing_consent = False
        self.login_count = 0
        self.login_streak = 0
        self.last_login = None
        self.last_login_date = None
        self.dark_mode_enabled = False
        self.sidebar_collapsed = False
        self.is_active = False
        self.email_verified = False
        self.profile_completed = False
        self.deactivation_reason = 'Konto usunięte (RODO art. 17)'

        # 2. Usunięcie kolekcji + plików z dysku
        collection_items = CollectionItem.query.filter_by(user_id=user_id).all()
        for item in collection_items:
            for img in item.images:
                # Usuń pliki z dysku
                for path_attr in ['path_original', 'path_compressed']:
                    path = getattr(img, path_attr, None)
                    if path:
                        full_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), '..', 'static', path)
                        if os.path.exists(full_path):
                            try:
                                os.remove(full_path)
                            except OSError:
                                pass
            db.session.delete(item)

        # 3. Zamówienia — user_id → NULL (zachowujemy dla rachunkowości)
        from modules.orders.models import Order, OrderComment, ShippingRequest
        Order.query.filter_by(user_id=user_id).update({'user_id': None})
        OrderComment.query.filter_by(user_id=user_id).update({'user_id': None})
        ShippingRequest.query.filter_by(user_id=user_id).update({'user_id': None})

        # 4. Pupile — żywe odchodzą do gwiazd, imiona (dane użytkownika) znikają,
        #    zdarzenia usunięte (modules/pets/actions.py; bez commitu — commituje wołający)
        from modules.pets.actions import anonymize_user_pets
        anonymize_user_pets(self)

    # ============================================
    # Class Methods
    # ============================================

    @classmethod
    def get_by_email(cls, email):
        """
        Znajduje użytkownika po emailu

        Args:
            email (str): Email użytkownika

        Returns:
            User|None: Obiekt użytkownika lub None
        """
        return cls.query.filter_by(email=email).first()

    @classmethod
    def get_by_reset_token(cls, token):
        """
        Znajduje użytkownika po tokenie resetu hasła

        Args:
            token (str): Token resetu

        Returns:
            User|None: Obiekt użytkownika lub None
        """
        return cls.query.filter_by(password_reset_token=token).first()

    @classmethod
    def get_by_verification_token(cls, token):
        """
        Znajduje użytkownika po tokenie weryfikacji

        Args:
            token (str): Token weryfikacji

        Returns:
            User|None: Obiekt użytkownika lub None
        """
        return cls.query.filter_by(email_verification_token=token).first()

    @classmethod
    def get_by_google_id(cls, google_id):
        """Znajduje użytkownika po Google ID"""
        if not google_id:
            return None
        return cls.query.filter_by(google_id=google_id).first()

    @classmethod
    def get_by_facebook_id(cls, facebook_id):
        """Znajduje użytkownika po Facebook ID"""
        if not facebook_id:
            return None
        return cls.query.filter_by(facebook_id=facebook_id).first()

    # ============================================
    # Flask-Login Required Methods
    # ============================================

    def get_id(self):
        """Identyfikator do sesji i ciasteczka „zapamiętaj mnie" (Flask-Login): `<id>:<odcisk hasła>`.

        Zmiana hasła zmienia odcisk, więc wszystkie wcześniejsze sesje/ciasteczka przestają
        pasować (weryfikuje to `load_user_from_session_id`).
        """
        return f'{self.id}:{self.password_fingerprint()}'

    @classmethod
    def load_user_from_session_id(cls, session_id):
        """user_loader Flask-Login: zwraca użytkownika albo None (= wylogowany).

        Odrzuca konta nieaktywne (dezaktywowane przez admina, w trakcie usuwania) oraz
        sesje z nieaktualnym odciskiem hasła. Stare sesje sprzed wdrożenia (sam `<id>`)
        są akceptowane, dopóki hasło nie zostało zmienione — wdrożenie nikogo nie wylogowuje.
        """
        raw_id, sep, fingerprint = str(session_id).partition(':')
        try:
            user = db.session.get(cls, int(raw_id))
        except (TypeError, ValueError):
            return None
        if user is None or not user.is_active:
            return None
        if sep:
            if not hmac.compare_digest(fingerprint, user.password_fingerprint()):
                return None
        elif user.password_changed_at is not None:
            return None
        return user

    @property
    def is_authenticated(self):
        """Sprawdza czy użytkownik jest zalogowany"""
        return True

    @property
    def is_anonymous(self):
        """Sprawdza czy użytkownik jest anonimowy"""
        return False

    def get_user_id(self):
        """Alias dla get_id()"""
        return self.get_id()


class Settings(db.Model):
    """
    Model ustawień aplikacji
    Tabela: settings
    """
    __tablename__ = 'settings'

    # Primary Key
    id = db.Column(db.Integer, primary_key=True)

    # Settings Key-Value
    key = db.Column(db.String(100), unique=True, nullable=False, index=True)
    value = db.Column(db.Text)
    type = db.Column(
        db.Enum('string', 'integer', 'boolean', 'json', name='setting_types'),
        default='string',
        nullable=False
    )
    description = db.Column(db.String(500))

    # Timestamps
    updated_at = db.Column(
        UTCDateTime,
        default=utcnow,
        onupdate=utcnow
    )
    updated_by = db.Column(db.Integer, db.ForeignKey('users.id'))

    def __repr__(self):
        return f'<Settings {self.key}={self.value}>'

    @classmethod
    def get_value(cls, key, default=None):
        """
        Pobiera wartość ustawienia

        Args:
            key (str): Klucz ustawienia
            default: Wartość domyślna jeśli nie znaleziono

        Returns:
            Wartość ustawienia lub default (skonwertowana na odpowiedni typ)
        """
        setting = cls.query.filter_by(key=key).first()
        if not setting:
            return default

        # Convert value based on type
        if setting.type == 'boolean':
            return setting.value.lower() in ('true', '1', 'yes')
        elif setting.type == 'integer':
            return int(setting.value)
        elif setting.type == 'json':
            import json
            return json.loads(setting.value)
        else:  # string
            return setting.value

    @classmethod
    def set_value(cls, key, value, updated_by=None, type='string', description=None):
        """
        Ustawia wartość ustawienia

        Args:
            key (str): Klucz ustawienia
            value: Wartość
            updated_by (int): ID użytkownika aktualizującego
            type (str): Typ wartości
            description (str): Opis ustawienia
        """
        setting = cls.query.filter_by(key=key).first()

        if setting:
            setting.value = str(value)
            setting.type = type
            if updated_by:
                setting.updated_by = updated_by
            if description:
                setting.description = description
        else:
            setting = cls(
                key=key,
                value=str(value),
                type=type,
                updated_by=updated_by,
                description=description
            )
            db.session.add(setting)

        db.session.commit()
        return setting


class ShippingAddress(db.Model):
    """
    Model adresu dostawy klienta
    Obsługuje adresy domowe oraz punkty odbioru (InPost, Orlen Paczka)
    Tabela: shipping_addresses
    """
    __tablename__ = 'shipping_addresses'

    # Primary Key
    id = db.Column(db.Integer, primary_key=True)

    # Foreign Key
    user_id = db.Column(
        db.Integer,
        db.ForeignKey('users.id', ondelete='CASCADE'),
        nullable=False,
        index=True
    )

    # Address Type: 'home' lub 'pickup_point'
    address_type = db.Column(db.String(20), nullable=False)

    # Nazwa adresu (przyjazna nazwa do identyfikacji, np. "Dom", "Biuro", "Mama")
    name = db.Column(db.String(100), nullable=True)

    # Pickup Point fields (dla address_type='pickup_point')
    pickup_courier = db.Column(db.String(50), nullable=True)  # 'InPost' lub 'Orlen Paczka'
    pickup_point_id = db.Column(db.String(50), nullable=True)  # ID paczkomatu (np. 'KRA010', 'WAW001')
    pickup_address = db.Column(db.String(500), nullable=True)  # Pełny adres punktu
    pickup_postal_code = db.Column(db.String(10), nullable=True)
    pickup_city = db.Column(db.String(100), nullable=True)

    # Home Address fields (dla address_type='home')
    shipping_name = db.Column(db.String(200), nullable=True)  # Imię i nazwisko odbiorcy
    shipping_address = db.Column(db.String(500), nullable=True)  # Ulica i numer
    shipping_postal_code = db.Column(db.String(10), nullable=True)
    shipping_city = db.Column(db.String(100), nullable=True)
    shipping_voivodeship = db.Column(db.String(50), nullable=True)
    shipping_country = db.Column(db.String(100), nullable=True, default='Polska')

    # Metadata
    is_default = db.Column(db.Boolean, default=False, index=True)  # Czy domyślny adres
    is_active = db.Column(db.Boolean, default=True, index=True)  # Soft delete

    # Timestamps
    created_at = db.Column(UTCDateTime, default=utcnow)
    updated_at = db.Column(UTCDateTime, default=utcnow, onupdate=utcnow)

    # Relationship
    user = db.relationship('User', back_populates='shipping_addresses')

    def __repr__(self):
        if self.address_type == 'pickup_point':
            return f'<ShippingAddress {self.pickup_courier} {self.pickup_point_id}>'
        else:
            return f'<ShippingAddress {self.shipping_name} - {self.shipping_city}>'

    @property
    def is_delivery_enabled(self):
        """Czy na ten adres można dziś zlecić wysyłkę.

        Od 07.12.2026 wysyłamy tylko do Paczkomatów InPost — kurier na adres domowy
        i Orlen Paczka są wyłączone. Stare adresy tego typu zostają na koncie klientki,
        ale nie da się na nie wysłać.
        """
        return self.delivery_enabled_for(self.address_type, self.pickup_courier)

    @staticmethod
    def delivery_enabled_for(address_type, pickup_courier):
        """Ta sama reguła dla danych z formularza (adres jeszcze niezapisany)."""
        if address_type != 'pickup_point':
            return False
        courier = (pickup_courier or '').lower()
        return 'inpost' in courier or 'paczkomat' in courier

    @property
    def display_name(self):
        """Human-readable nazwa adresu do wyświetlenia"""
        # Jeśli jest nazwa własna, użyj jej
        if self.name:
            return self.name
        # Fallback do generowanej nazwy
        if self.address_type == 'pickup_point':
            return f"{self.pickup_courier} - {self.pickup_point_id}"
        else:
            return f"{self.shipping_name}, {self.shipping_city}"

    @property
    def full_address(self):
        """Pełny adres do wyświetlenia"""
        if self.address_type == 'pickup_point':
            # Include pickup point code (e.g. paczkomat ID)
            point_id = f" ({self.pickup_point_id})" if self.pickup_point_id else ""
            return f"{self.pickup_address}, {self.pickup_postal_code} {self.pickup_city}{point_id}"
        else:
            return f"{self.shipping_address}, {self.shipping_postal_code} {self.shipping_city}"


# ============================================
# User Groups (grupy odbiorcow prywatnych stron)
# ============================================

user_group_members = db.Table(
    'user_group_members',
    db.Column('id', db.Integer, primary_key=True),
    db.Column('user_group_id', db.Integer, db.ForeignKey('user_groups.id', ondelete='CASCADE'), nullable=False),
    db.Column('user_id', db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
    db.Column('added_at', UTCDateTime, default=utcnow),
    db.UniqueConstraint('user_group_id', 'user_id', name='unique_user_group_member'),
)


class UserGroup(db.Model):
    """Grupa uzytkownikow (widoczna tylko dla admina) - odbiorcy prywatnych stron sprzedazy."""
    __tablename__ = 'user_groups'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    description = db.Column(db.Text, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(UTCDateTime, default=utcnow)
    updated_at = db.Column(UTCDateTime, default=utcnow, onupdate=utcnow)

    members = db.relationship(
        'User',
        secondary=user_group_members,
        backref=db.backref('_user_groups', lazy='dynamic'),
        lazy='select',
    )

    @property
    def member_count(self):
        from sqlalchemy import select, func
        return db.session.scalar(
            select(func.count())
            .select_from(user_group_members)
            .where(user_group_members.c.user_group_id == self.id)
        ) or 0

    def __repr__(self):
        return f'<UserGroup {self.name}>'
