# -*- coding: utf-8 -*-
"""
EpicClaimer - reclama solo los juegos gratis de Epic Games Store.

Usa tu Edge (o Chrome) con un perfil aparte donde inicias sesion una vez.
Solo hace clic cuando el boton dice "Get" (gratis); nunca compra nada de paga.

Uso:
  EpicClaimer.exe                 revisa y reclama (la 1a vez te pide iniciar sesion)
  EpicClaimer.exe --instalar      crea la tarea diaria en Windows
  EpicClaimer.exe --desinstalar   borra la tarea diaria
  EpicClaimer.exe --auto          modo silencioso (lo usa la tarea programada)

Archivos en %LOCALAPPDATA%\\EpicClaimer: perfil\\, registro.txt, historial.json
"""
import ctypes
import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from xml.sax.saxutils import escape

from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

APP = "EpicClaimer"
TAREA = "EpicClaimer"
HORA_TAREA = "10:15"  # Epic cambia los juegos a las 16:00 UTC (9-10 am en CDMX)

BASE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / APP
PERFIL = BASE / "perfil"
LOG = BASE / "registro.txt"
HIST = BASE / "historial.json"

URL_FREE = "https://store.epicgames.com/en-US/free-games"
URL_LOGIN = ("https://www.epicgames.com/id/login?lang=en-US&noHostRedirect=true"
             "&redirectUrl=" + URL_FREE)
URL_API = ("https://store-site-backend-static-ipv4.ak.epicgames.com/freeGamesPromotions"
           "?locale=en-US&country=MX&allowCountries=MX")

SEL_COMPRA = 'button[data-testid="purchase-cta-button"]'
SEL_IFRAME = "#webPurchaseContainer iframe"
SEL_GRATIS = 'a:has(span:text-is("Free Now"))'
SEL_CONTINUE = 'button:has-text("Continue")'

AUTO = "--auto" in sys.argv
ES_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if ES_WIN else 0
_MUTEX = None

# ----------------------------------------------------------------- utilidades

def log(texto):
    linea = f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {texto}"
    if sys.stdout:
        try:
            print(linea, flush=True)
        except Exception:
            pass
    try:
        BASE.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(linea + "\n")
    except Exception:
        pass


MB_OK, MB_YESNO = 0x0, 0x4
MB_ERR, MB_WARN, MB_INFO = 0x10, 0x30, 0x40
MB_TOP = 0x40000 | 0x10000  # TOPMOST | SETFOREGROUND
IDYES = 6


def aviso(texto, flags=MB_INFO, segundos=0):
    """Ventanita de Windows. Con 'segundos' se cierra sola."""
    if not ES_WIN:
        log(f"[aviso] {texto}")
        return 0
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    flags |= MB_TOP
    if segundos:
        try:
            f = u32.MessageBoxTimeoutW
            f.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                          wintypes.UINT, wintypes.WORD, wintypes.DWORD]
            f.restype = ctypes.c_int
            return f(None, texto, APP, flags, 0, segundos * 1000)
        except AttributeError:
            pass
    return u32.MessageBoxW(None, texto, APP, flags)


def aviso_async(texto, flags=MB_WARN):
    """Aviso que no detiene el programa (para login / captcha)."""
    if ES_WIN:
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            pass
    threading.Thread(target=aviso, args=(texto, flags, 0), daemon=True).start()


def una_instancia():
    global _MUTEX
    if not ES_WIN:
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _MUTEX = k32.CreateMutexW(None, False, "Local\\EpicClaimerMutex")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def cargar_hist():
    try:
        return json.loads(HIST.read_text(encoding="utf-8"))
    except Exception:
        return {}


def guardar_hist(h):
    HIST.write_text(json.dumps(h, indent=2, ensure_ascii=False), encoding="utf-8")


def visible(loc):
    try:
        return loc.count() > 0 and loc.first.is_visible()
    except PWError:
        return False

# ----------------------------------------------------------- tarea programada

def _comando_tarea():
    if getattr(sys, "frozen", False):  # corriendo como .exe
        return sys.executable, "--auto"
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pyw if pyw.exists() else sys.executable)
    return exe, f'"{Path(__file__).resolve()}" --auto'


def _schtasks(*args):
    return subprocess.run(["schtasks", *args], capture_output=True, text=True,
                          encoding="oem", errors="replace", creationflags=NO_WINDOW)


def tarea_existe():
    if not ES_WIN:
        return True
    return _schtasks("/Query", "/TN", TAREA).returncode == 0


def instalar_tarea():
    if not ES_WIN:
        return "La tarea programada solo funciona en Windows."
    cmd, args = _comando_tarea()
    usuario = f'{os.environ.get("USERDOMAIN", "")}\\{os.environ.get("USERNAME", "")}'.lstrip("\\")
    inicio = f"{dt.date.today():%Y-%m-%d}T{HORA_TAREA}:00"
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Reclama los juegos gratis de Epic Games Store</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{inicio}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(usuario)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(cmd)}</Command>
      <Arguments>{escape(args)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""
    BASE.mkdir(parents=True, exist_ok=True)
    ruta = BASE / "tarea.xml"
    ruta.write_text(xml, encoding="utf-16")
    r = _schtasks("/Create", "/TN", TAREA, "/XML", str(ruta), "/F")
    if r.returncode == 0:
        return (f"Listo: se ejecutará solo todos los días a las {HORA_TAREA}.\n"
                "Si la PC está apagada a esa hora, corre en cuanto la prendas.")
    return f"No pude crear la tarea:\n{(r.stderr or r.stdout).strip()}"


def desinstalar_tarea():
    if not ES_WIN:
        return "Nada que borrar."
    r = _schtasks("/Delete", "/TN", TAREA, "/F")
    return "Tarea diaria eliminada." if r.returncode == 0 else (r.stderr or r.stdout).strip()

# ------------------------------------------------------------------ navegador

def _cookies_iniciales():
    ahora = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return [
        # salta el filtro de edad (+18)
        {"name": "HasAcceptedAgeGates",
         "value": "USK:9007199254740991,general:18,EPIC SUGGESTED RATING:18",
         "domain": "store.epicgames.com", "path": "/"},
        # oculta el banner de cookies
        {"name": "OptanonAlertBoxClosed", "value": ahora,
         "domain": ".epicgames.com", "path": "/"},
    ]


def abrir_navegador(p):
    ultimo = None
    for canal in ("msedge", "chrome"):
        try:
            ctx = p.chromium.launch_persistent_context(
                str(PERFIL / canal), channel=canal, headless=False,
                locale="en-US", viewport={"width": 1280, "height": 860})
            ctx.add_cookies(_cookies_iniciales())
            log(f"Navegador: {canal}")
            return ctx
        except PWError as e:
            ultimo = e
            msg = str(e).lower()
            if "not found" in msg or "doesn't exist" in msg or "no such file" in msg:
                continue  # ese navegador no está instalado, probar el siguiente
            raise
    raise RuntimeError(f"No encontré Edge ni Chrome instalados.\n{ultimo}")


def cerrar_cookies(page):
    try:
        page.locator("#onetrust-accept-btn-handler").click(timeout=2500)
    except (PWTimeout, PWError):
        pass

# ---------------------------------------------------------------------- sesión

def sesion_activa(page, espera=15):
    try:
        nav = page.locator("egs-navigation").first
        nav.wait_for(state="attached", timeout=espera * 1000)
        for _ in range(espera):
            if nav.get_attribute("isloggedin") == "true":
                return True
            page.wait_for_timeout(1000)
    except (PWTimeout, PWError):
        pass
    return False


def asegurar_sesion(page):
    page.goto(URL_FREE, wait_until="domcontentloaded")
    cerrar_cookies(page)
    if sesion_activa(page):
        return True
    log("No hay sesión iniciada; abriendo login.")
    page.goto(URL_LOGIN, wait_until="domcontentloaded")
    aviso_async("Inicia sesión en Epic Games en la ventana del navegador.\n"
                "Marca 'Recordarme' para que no te lo vuelva a pedir.\n\n"
                "Tienes 10 minutos.")
    limite = time.time() + 600
    while time.time() < limite:
        page.wait_for_timeout(3000)
        if "store.epicgames.com" in page.url and sesion_activa(page, 5):
            log("Sesión iniciada.")
            return True
    return False

# --------------------------------------------------------------- juegos gratis

def juegos_api(page):
    """Respaldo: lista oficial de promociones de Epic."""
    urls = []
    try:
        data = page.request.get(URL_API, timeout=30000).json()
        for e in data["data"]["Catalog"]["searchStore"]["elements"]:
            precio = (((e.get("price") or {}).get("totalPrice") or {}).get("discountPrice"))
            promos = ((e.get("promotions") or {}).get("promotionalOffers")) or []
            if precio != 0 or not promos:
                continue
            slug = None
            for m in ((e.get("catalogNs") or {}).get("mappings")) or []:
                if m.get("pageType") == "productHome":
                    slug = m.get("pageSlug")
                    break
            if not slug:
                for m in e.get("offerMappings") or []:
                    slug = m.get("pageSlug")
                    break
            slug = slug or e.get("productSlug")
            if not slug:
                continue
            tipo = "bundles" if e.get("offerType") == "BUNDLE" else "p"
            urls.append(f"https://store.epicgames.com/en-US/{tipo}/{slug.split('/')[0]}")
    except Exception as ex:
        log(f"Falló la API de promociones: {ex}")
    return urls


def juegos_gratis(page):
    page.goto(URL_FREE, wait_until="domcontentloaded")
    urls = []
    try:
        page.locator(SEL_GRATIS).first.wait_for(timeout=30000)
        page.wait_for_timeout(1500)
        for a in page.locator(SEL_GRATIS).all():
            href = a.get_attribute("href") or ""
            if href:
                urls.append(href if href.startswith("http") else "https://store.epicgames.com" + href)
    except PWTimeout:
        log("No vi tarjetas 'Free Now' en la página; usando la API de Epic.")
    if not urls:
        urls = juegos_api(page)
    return list(dict.fromkeys(urls))  # sin duplicados

# ------------------------------------------------------------------- reclamar

def texto_boton(page):
    compra = page.locator(SEL_COMPRA).first
    page.locator(SEL_COMPRA).or_(page.locator(SEL_CONTINUE)).first.wait_for(timeout=40000)
    if not visible(page.locator(SEL_COMPRA)) and visible(page.locator(SEL_CONTINUE)):
        page.locator(SEL_CONTINUE).first.click()  # aviso de contenido maduro
    compra.wait_for(timeout=30000)
    texto = ""
    for _ in range(30):
        texto = " ".join((compra.inner_text() or "").split()).lower()
        if texto and "loading" not in texto:
            break
        page.wait_for_timeout(500)
    return texto


def abrir_checkout(page, segundos=45):
    limite = time.time() + segundos
    while time.time() < limite:
        try:
            if page.locator(SEL_IFRAME).count():
                return True
            cont = page.locator(SEL_CONTINUE)  # "dispositivo no soportado", etc.
            for i in range(cont.count()):
                if cont.nth(i).is_visible():
                    cont.nth(i).click()
                    break
            agree = page.locator("input#agree")  # EULA del juego
            if visible(agree):
                agree.first.check()
                page.locator('button:has-text("Accept")').first.click()
        except PWError:
            pass
        page.wait_for_timeout(1000)
    return False


def esperar_resultado(page, fr, titulo):
    exito = page.locator("text=Thanks for your order!")
    captcha_fr = fr.locator("#h_captcha_challenge_checkout_free_prod iframe, .h_captcha_challenge iframe")
    captcha_pg = page.locator(".h_captcha_challenge iframe")
    errores = fr.locator(".payment__errors")
    avisado = False
    limite = time.time() + 60
    while time.time() < limite:
        try:
            if exito.count():
                return True, ""
            if not avisado and (visible(captcha_fr) or visible(captcha_pg)):
                avisado = True
                limite = time.time() + 600
                log(f"Captcha en '{titulo}', esperando a que lo resuelvas...")
                aviso_async(f"Epic pidió un captcha para:\n{titulo}\n\n"
                            "Resuélvelo en la ventana del navegador (tienes 10 minutos).")
            if visible(errores):
                t = errores.first.inner_text().strip()
                if t:
                    return False, t
        except PWError:
            pass
        page.wait_for_timeout(1500)
    return False, "tiempo agotado"


def reclamar(page, url):
    page.goto(url, wait_until="domcontentloaded")
    texto = texto_boton(page)
    titulo = (page.title() or url).split(" | ")[0].strip() or url

    if "in library" in texto or "owned" in texto:
        return titulo, "ya lo tenías"
    if "base game" in texto:
        return titulo, "requiere el juego base"
    if texto not in ("get", "get free"):
        return titulo, f"omitido (botón: '{texto}')"  # nunca compra nada de paga

    page.locator(SEL_COMPRA).first.click()
    if not abrir_checkout(page):
        if "in library" in texto_boton(page):
            return titulo, "reclamado"
        return titulo, "error: no se abrió la ventana de pedido"

    fr = page.frame_locator(SEL_IFRAME)
    pedir = fr.locator('button:has-text("Place Order"):not(:has(.payment-loading--loading))')
    try:
        pedir.wait_for(timeout=60000)
    except PWTimeout:
        return titulo, "error: no apareció 'Place Order'"
    page.wait_for_timeout(800)
    pedir.click()
    try:
        fr.locator('button:has-text("I Accept")').click(timeout=4000)
    except (PWTimeout, PWError):
        pass

    ok, detalle = esperar_resultado(page, fr, titulo)
    if ok:
        return titulo, "reclamado"
    # comprobación final: recargar y ver si ya está en la biblioteca
    page.goto(url, wait_until="domcontentloaded")
    if "in library" in texto_boton(page):
        return titulo, "reclamado"
    return titulo, f"error: {detalle}"

# ------------------------------------------------------------------------ main

def main():
    BASE.mkdir(parents=True, exist_ok=True)
    try:
        if LOG.exists() and LOG.stat().st_size > 1_000_000:
            LOG.unlink()
    except OSError:
        pass

    if "--desinstalar" in sys.argv:
        aviso(desinstalar_tarea())
        return
    if "--instalar" in sys.argv:
        aviso(instalar_tarea())
        return
    if not una_instancia():
        log("Ya hay otra ejecución abierta; salgo.")
        if not AUTO:
            aviso("EpicClaimer ya se está ejecutando.", MB_WARN)
        return
    if not AUTO and ES_WIN and not tarea_existe():
        r = aviso("¿Quieres que se ejecute solo todos los días a las "
                  f"{HORA_TAREA}?\n(Si la PC está apagada a esa hora, corre en cuanto la prendas.)",
                  MB_YESNO | MB_INFO)
        if r == IDYES:
            log(instalar_tarea())

    log("===== Inicio =====")
    hist = cargar_hist()
    resultados = []
    with sync_playwright() as p:
        ctx = abrir_navegador(p)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            if not asegurar_sesion(page):
                log("No se inició sesión a tiempo.")
                aviso("No se inició sesión en Epic Games, no reclamé nada.\n"
                      "Vuelve a abrir EpicClaimer cuando puedas.", MB_WARN, 300 if AUTO else 0)
                return
            usuario = page.locator("egs-navigation").first.get_attribute("displayname") or "?"
            log(f"Cuenta: {usuario}")
            urls = juegos_gratis(page)
            log(f"Juegos gratis ahorita: {len(urls)}")
            for url in urls:
                try:
                    titulo, estado = reclamar(page, url)
                except Exception as e:
                    linea = (str(e).splitlines() or [""])[0][:150]
                    titulo, estado = url, f"error: {type(e).__name__}: {linea}"
                log(f"  {titulo} -> {estado}")
                resultados.append((titulo, estado))
                if estado == "reclamado":
                    hist[url] = {"titulo": titulo, "cuenta": usuario,
                                 "fecha": f"{dt.datetime.now():%Y-%m-%d %H:%M}"}
                    guardar_hist(hist)
        finally:
            try:
                ctx.close()
            except Exception:
                pass

    nuevos = [t for t, e in resultados if e == "reclamado"]
    fallas = [f"• {t}: {e}" for t, e in resultados if e.startswith("error")]
    log(f"Fin. Nuevos: {len(nuevos)} | Con error: {len(fallas)}")
    if nuevos or fallas or not AUTO:
        partes = []
        if nuevos:
            partes.append("Reclamados:\n" + "\n".join(f"• {t}" for t in nuevos))
        if fallas:
            partes.append("Con problema:\n" + "\n".join(fallas))
        if not partes:
            partes.append("Nada nuevo: ya tienes todos los juegos gratis de ahorita."
                          if resultados else "No encontré juegos gratis ahorita.")
        aviso("\n\n".join(partes), MB_WARN if fallas else MB_INFO, 120 if AUTO else 0)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log("ERROR:\n" + traceback.format_exc())
        aviso(f"Algo falló:\n{e}\n\nRevisa el registro:\n{LOG}", MB_ERR, 300 if AUTO else 0)
