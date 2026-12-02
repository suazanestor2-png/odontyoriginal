from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

# Las fechas de negocio (citas, facturas, pagos) se manejan en hora de Colombia
BOGOTA_TZ = ZoneInfo("America/Bogota")


def today_bogota() -> date:
    return datetime.now(BOGOTA_TZ).date()


def now_bogota() -> datetime:
    """Fecha y hora actual en Colombia, sin zona (para comparar con fecha + hora de una cita)."""
    return datetime.now(BOGOTA_TZ).replace(tzinfo=None)


def limites_utc(desde: date | None, hasta: date | None) -> tuple[datetime | None, datetime | None]:
    """Dias de Colombia -> limites en UTC (sin zona) para filtrar columnas que se guardan en UTC.

    Devuelve (inicio, fin_exclusivo): usar `col >= inicio` y `col < fin_exclusivo`.
    Ej. el 1 de diciembre en Bogota va de 2026-12-01 05:00 UTC a 2026-12-02 05:00 UTC.
    """
    utc = ZoneInfo("UTC")

    def a_utc(d: date) -> datetime:
        return datetime.combine(d, time.min, BOGOTA_TZ).astimezone(utc).replace(tzinfo=None)

    return (a_utc(desde) if desde else None, a_utc(hasta + timedelta(days=1)) if hasta else None)
