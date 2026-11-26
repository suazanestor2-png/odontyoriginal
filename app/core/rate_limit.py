"""Limite de peticiones por IP para los endpoints publicos (login, recuperar clave, registro).

Ventana deslizante en memoria: suficiente con una sola instancia en Render. Si algun dia se
corren varias instancias, el contador debe pasar a un almacen compartido (por ejemplo Redis).
"""
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

from app.core.config import settings


def ip_real(request: Request) -> str:
    """IP del cliente detras de los proxies de confianza.

    Cada proxy agrega al final de X-Forwarded-For la IP que le hablo. Los primeros valores los
    puede inventar el cliente, asi que se toma el que puso el ultimo proxy de confianza:
    RATE_LIMIT_PROXY_HOPS=1 si solo esta Render; 2 si ademas pasa por el rewrite de Vercel.
    """
    reenviada = request.headers.get("x-forwarded-for")
    saltos = settings.RATE_LIMIT_PROXY_HOPS
    if reenviada and saltos > 0:
        ips = [ip.strip() for ip in reenviada.split(",") if ip.strip()]
        if ips:
            return ips[-min(saltos, len(ips))][:45]
    return request.client.host[:45] if request.client else "desconocida"


class LimitadorPorIP:
    def __init__(self) -> None:
        self._intentos: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def registrar(self, nombre: str, ip: str, maximo: int, ventana: int) -> int | None:
        """Cuenta un intento. Devuelve los segundos que faltan si se paso del limite, o None."""
        ahora = time.monotonic()
        with self._lock:
            cola = self._intentos[(nombre, ip)]
            while cola and cola[0] <= ahora - ventana:
                cola.popleft()
            if len(cola) >= maximo:
                return int(cola[0] + ventana - ahora) + 1
            cola.append(ahora)
            return None

    def reiniciar(self) -> None:
        with self._lock:
            self._intentos.clear()


limitador = LimitadorPorIP()


def limitar(nombre: str, maximo: int, ventana_segundos: int):
    """Dependencia de FastAPI: maximo `maximo` peticiones por IP cada `ventana_segundos`."""

    def _dependencia(request: Request) -> None:
        if not settings.RATE_LIMIT_ENABLED:
            return
        espera = limitador.registrar(nombre, ip_real(request), maximo, ventana_segundos)
        if espera is not None:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "code": "RATE_LIMITED",
                    "message": f"Demasiados intentos. Intenta de nuevo en {espera} segundos.",
                    "retry_after": espera,
                },
                headers={"Retry-After": str(espera)},
            )

    return _dependencia
