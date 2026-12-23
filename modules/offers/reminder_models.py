"""
Modele konfiguracji i logowania przypomnień o płatnościach.
"""
from extensions import db
from utils.timeutil import UTCDateTime, utcnow


class PaymentReminderConfig(db.Model):
    """Globalna konfiguracja reguł przypomnień o płatnościach."""
    __tablename__ = 'payment_reminder_configs'

    id = db.Column(db.Integer, primary_key=True)
    reminder_type = db.Column(db.String(30), nullable=False)  # 'before_deadline' | 'after_order_placed'
    hours = db.Column(db.Integer, nullable=False)
    payment_stage = db.Column(db.String(30), nullable=False, default='product')
    enabled = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(UTCDateTime, default=utcnow)

    logs = db.relationship('PaymentReminderLog', back_populates='config', lazy='dynamic')

    def __repr__(self):
        return f'<PaymentReminderConfig {self.reminder_type} {self.hours}h>'


class PaymentReminderLog(db.Model):
    """Log wysłanych przypomnień — zapobiega duplikacji (per zamówienie, regułę i etap)."""
    __tablename__ = 'payment_reminder_logs'
    __table_args__ = (
        db.UniqueConstraint('order_id', 'config_id', 'stage', name='uq_reminder_log_order_config_stage'),
    )

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey('orders.id'), nullable=False)
    config_id = db.Column(db.Integer, db.ForeignKey('payment_reminder_configs.id'), nullable=True)
    stage = db.Column(db.String(30), nullable=True)  # 'product'|'shipping_kr'|'customs_vat'|'domestic_shipping'; NULL dla wpisów sprzed migracji
    reminder_type = db.Column(db.String(30), nullable=True)  # 'deadline_exceeded' gdy config_id=NULL
    sent_at = db.Column(UTCDateTime, default=utcnow, nullable=False)

    config = db.relationship('PaymentReminderConfig', back_populates='logs')
    # cascade: usunięcie zamówienia kasuje jego logi przypomnień (order_id jest NOT NULL —
    # bez tego SQLAlchemy próbował wpisać NULL i usuwanie kończyło się błędem 500).
    order = db.relationship('Order', backref=db.backref('reminder_logs', lazy='dynamic',
                                                        cascade='all, delete-orphan'))

    def __repr__(self):
        return f'<PaymentReminderLog order={self.order_id} config={self.config_id} stage={self.stage}>'
