# -*- coding: utf-8 -*-
"""
EpicClaimer - reclama solo los juegos gratis de Epic Games Store.

Usa tu Chrome (o Edge, Brave, Vivaldi; se elige en el menu) con un perfil aparte donde inicias sesion una vez.
Solo hace clic cuando el boton dice "Get" (gratis); nunca compra nada de paga.

Uso:
  EpicClaimer.exe                 abre el menu (reclamar, sesion, tarea diaria)
  EpicClaimer.exe --reclamar      revisa y reclama ahora
  EpicClaimer.exe --login         iniciar sesion / cambiar de cuenta
  EpicClaimer.exe --logout        cerrar sesion (borra la sesion guardada en esta PC)
  EpicClaimer.exe --instalar      crea la tarea diaria en Windows
  EpicClaimer.exe --desinstalar   borra la tarea diaria
  EpicClaimer.exe --auto          modo silencioso (lo usa la tarea programada)

Archivos en %LOCALAPPDATA%\\EpicClaimer: perfil\\, registro.txt, historial.json, estado.json
"""
import ctypes
import datetime as dt
import json
import os
import re
import shutil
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
ESTADO = BASE / "estado.json"  # cuenta, si la sesión sigue viva, última revisión
CAPTURAS = BASE / "capturas"   # foto de la página cuando algo falla

URL_FREE = "https://store.epicgames.com/en-US/free-games"
URL_LOGIN = ("https://www.epicgames.com/id/login?lang=en-US&noHostRedirect=true"
             "&redirectUrl=" + URL_FREE)
URL_API = ("https://store-site-backend-static-ipv4.ak.epicgames.com/freeGamesPromotions"
           "?locale=en-US&country=MX&allowCountries=MX")

SEL_COMPRA = 'button[data-testid="purchase-cta-button"]'
# Si Epic cambia el data-testid, se busca el botón por su texto (en orden de prioridad)
TEXTOS_COMPRA = [
    r"get", r"get free", r"in library", r"owned", r"in your library",
    r"see base game", r"requires base game", r"buy now", r"pre-purchase",
    r"coming soon", r"unavailable",
]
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
IDTIMEOUT = 32000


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


def cargar_estado():
    try:
        return json.loads(ESTADO.read_text(encoding="utf-8"))
    except Exception:
        return {}


def guardar_estado(**cambios):
    e = cargar_estado()
    e.update(cambios)
    try:
        BASE.mkdir(parents=True, exist_ok=True)
        ESTADO.write_text(json.dumps(e, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def ahora():
    return f"{dt.datetime.now():%Y-%m-%d %H:%M}"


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


# clave -> (nombre, canal de Playwright o None, rutas posibles del .exe)
NAVEGADORES = {
    "chrome": ("Google Chrome", "chrome", [
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"]),
    "msedge": ("Microsoft Edge", "msedge", [
        r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
        r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"]),
    "brave": ("Brave", None, [
        r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%ProgramFiles(x86)%\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"]),
    "vivaldi": ("Vivaldi", None, [
        r"%LOCALAPPDATA%\Vivaldi\Application\vivaldi.exe",
        r"%ProgramFiles%\Vivaldi\Application\vivaldi.exe"]),
}


def ruta_navegador(clave):
    for r in NAVEGADORES[clave][2]:
        exe = Path(os.path.expandvars(r))
        if "%" not in str(exe) and exe.exists():
            return exe
    return None


def navegadores_instalados():
    return [k for k in NAVEGADORES if ruta_navegador(k)]


def navegador_elegido():
    """El que eligió el usuario; si no eligió, Chrome si está instalado."""
    elegido = cargar_estado().get("navegador")
    instalados = navegadores_instalados()
    if elegido in instalados:
        return elegido
    return instalados[0] if instalados else (elegido or "chrome")


def abrir_navegador(p):
    elegido = navegador_elegido()
    orden = [elegido] + [k for k in NAVEGADORES if k != elegido]
    ultimo = None
    for clave in orden:
        nombre, canal, _ = NAVEGADORES[clave]
        exe = ruta_navegador(clave)
        if not exe and not canal:
            continue  # no está instalado
        opciones = {"channel": canal} if canal else {"executable_path": str(exe)}
        try:
            ctx = p.chromium.launch_persistent_context(
                str(PERFIL / clave), headless=False, locale="en-US",
                chromium_sandbox=True,  # sin esto sale el letrero "--no-sandbox"
                viewport={"width": 1280, "height": 860}, **opciones)
            ctx.add_cookies(_cookies_iniciales())
            log(f"Navegador: {nombre}" + ("" if clave == elegido else
                                          f" (no pude abrir {NAVEGADORES[elegido][0]})"))
            return ctx
        except PWError as e:
            ultimo = e
            log(f"No pude abrir {nombre}: {(str(e).splitlines() or [''])[0][:150]}")
    raise RuntimeError("No pude abrir ningún navegador (Chrome, Edge, Brave o Vivaldi)."
                       f"\n{ultimo or ''}")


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


def cuenta_actual(page):
    try:
        return page.locator("egs-navigation").first.get_attribute("displayname") or "?"
    except PWError:
        return "?"


def hay_sesion(page):
    """True si Epic dice que hay sesión. Si no, lo anota en estado.json."""
    page.goto(URL_FREE, wait_until="domcontentloaded")
    cerrar_cookies(page)
    if sesion_activa(page):
        guardar_estado(cuenta=cuenta_actual(page), sesion_ok=True)
        return True
    caduco = bool(cargar_estado().get("cuenta"))
    log("La sesión de Epic caducó." if caduco else "No hay sesión iniciada.")
    guardar_estado(sesion_ok=False, sesion_caduco=ahora() if caduco else None)
    return False


def preguntar_login_auto():
    """En la tarea diaria: avisa que la sesión caducó y pregunta si entrar ya."""
    cuenta = cargar_estado().get("cuenta")
    extra = f" ({cuenta})" if cuenta else ""
    r = aviso(f"Tu sesión de Epic Games{extra} "
              f"{'caducó' if cuenta else 'no está iniciada'}, así que no puedo "
              "reclamar los juegos gratis.\n\n"
              "¿Quieres iniciar sesión ahora?\n"
              "(Si dices que no, abre EpicClaimer y usa 'Iniciar sesión' cuando puedas.)",
              MB_YESNO | MB_WARN, 15 * 60)
    if r != IDYES:
        log("Login pospuesto" + (" (sin respuesta)." if r == IDTIMEOUT else "."))
        return False
    return True


def _perfil_en_uso(carpeta):
    """Chrome/Edge dejan 'lockfile' abierto mientras usan el perfil."""
    lock = carpeta / "lockfile"
    if not lock.exists():
        return False
    try:
        lock.unlink()  # si se puede borrar, era uno viejo
        return False
    except OSError:
        return True


def login_manual(minutos=15):
    """Abre el navegador NORMAL (sin que la app lo controle) en el login de Epic.

    Epic bloquea el login en navegadores controlados por programas
    ("Incorrect response. Please refresh the page"), así que aquí la app no
    toca la página: tú inicias sesión, cierras la ventana, y después la app
    revisa que la sesión haya quedado guardada en el perfil.
    """
    clave = navegador_elegido()
    nombre = NAVEGADORES[clave][0]
    exe = ruta_navegador(clave)
    if not exe:
        aviso(f"No encontré {nombre} instalado. Elige otro navegador en el menú.", MB_ERR)
        return False
    carpeta = PERFIL / clave
    carpeta.mkdir(parents=True, exist_ok=True)
    if _perfil_en_uso(carpeta):
        aviso(f"Ya hay una ventana de {nombre} de EpicClaimer abierta.\n"
              "Ciérrala e inténtalo otra vez.", MB_WARN)
        return False

    log(f"Abriendo {nombre} normal para iniciar sesión.")
    guardar_estado(trabajando=f"Esperando a que inicies sesión y CIERRES la ventana de {nombre}…")
    try:
        return _esperar_ventana(exe, carpeta, nombre, minutos)
    finally:
        guardar_estado(trabajando=None)


def _esperar_ventana(exe, carpeta, nombre, minutos):
    proc = subprocess.Popen([str(exe), f"--user-data-dir={carpeta}", "--no-first-run",
                             "--no-default-browser-check", "--new-window", URL_LOGIN])
    aviso_async(f"Se abrió una ventana de {nombre}.\n\n"
                "1. Inicia sesión en Epic Games.\n"
                "2. Marca 'Remember me' / 'Recordarme' (¡importante!).\n"
                f"3. Cuando ya veas la tienda, CIERRA esa ventana de {nombre}.\n\n"
                f"Tienes {minutos} minutos.", MB_INFO)
    limite = time.time() + minutos * 60
    time.sleep(5)
    while proc.poll() is None or _perfil_en_uso(carpeta):
        if time.time() > limite:
            log("Se acabó el tiempo para iniciar sesión.")
            try:
                proc.terminate()
            except OSError:
                pass
            return False
        time.sleep(2)
    time.sleep(2)
    guardar_estado(trabajando="Revisando que la sesión quedó guardada…")
    return verificar_sesion()


def verificar_sesion():
    with sync_playwright() as p:
        ctx = abrir_navegador(p)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(URL_FREE, wait_until="domcontentloaded")
            cerrar_cookies(page)
            if sesion_activa(page, 20):
                cuenta = cuenta_actual(page)
                log(f"Sesión iniciada: {cuenta}")
                guardar_estado(cuenta=cuenta, sesion_ok=True, sesion_desde=ahora(),
                               sesion_caduco=None)
                return True
        finally:
            try:
                ctx.close()
            except Exception:
                pass
    log("Cerraste el navegador pero no vi la sesión iniciada.")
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

# ------------------------------------------------- fecha de nacimiento (+18)

MESES = ["January", "February", "March", "April", "May", "June", "July",
         "August", "September", "October", "November", "December"]


def fecha_nacimiento():
    """(año, mes, día) guardada, o None."""
    try:
        y, m, d = (int(x) for x in cargar_estado().get("fecha_nacimiento", "").split("-"))
        dt.date(y, m, d)
        return y, m, d
    except Exception:
        return None


def pedir_fecha_nacimiento():
    """Ventanita para escribir la fecha de nacimiento. Devuelve (a, m, d) o None."""
    try:
        import tkinter as tk
    except ImportError:
        return None
    actual = fecha_nacimiento()
    res = {}
    root = tk.Tk()
    root.title(APP)
    root.resizable(False, False)
    root.attributes("-topmost", True)
    f = tk.Frame(root, padx=16, pady=12)
    f.pack()
    tk.Label(f, text="Tu fecha de nacimiento", font=("Segoe UI", 12, "bold")).grid(
        row=0, column=0, columnspan=6, sticky="w")
    tk.Label(f, text="Epic la pide en juegos para mayores de edad.\n"
                     "Se guarda solo en esta PC.", font=("Segoe UI", 9), fg="#555",
             justify="left").grid(row=1, column=0, columnspan=6, sticky="w", pady=(0, 8))
    campos = []
    for col, (txt, ancho, val) in enumerate([("Día", 3, actual and actual[2]),
                                             ("Mes", 3, actual and actual[1]),
                                             ("Año", 5, actual and actual[0])]):
        tk.Label(f, text=txt, font=("Segoe UI", 10)).grid(row=2, column=col * 2, padx=(0, 4))
        e = tk.Entry(f, width=ancho, font=("Segoe UI", 11), justify="center")
        if val:
            e.insert(0, str(val))
        e.grid(row=2, column=col * 2 + 1, padx=(0, 10))
        campos.append(e)
    error = tk.Label(f, text="", fg="#b42318", font=("Segoe UI", 9))
    error.grid(row=3, column=0, columnspan=6, sticky="w")

    def guardar(_=None):
        try:
            d, m, y = (int(c.get()) for c in campos)
            fecha = dt.date(y, m, d)
            if not (1900 < y <= dt.date.today().year):
                raise ValueError
        except ValueError:
            error.config(text="Fecha no válida (ej. 25 / 3 / 1995).")
            return
        guardar_estado(fecha_nacimiento=f"{fecha:%Y-%m-%d}")
        res["f"] = (y, m, d)
        root.destroy()

    tk.Button(f, text="Guardar", width=12, command=guardar).grid(
        row=4, column=0, columnspan=6, pady=(8, 0))
    root.bind("<Return>", guardar)
    campos[0].focus_force()
    root.mainloop()
    return res.get("f")


SEL_EDAD = "text=/date of birth|birthdate|enter your age|fecha de nacimiento/i >> visible=true"


def _candidatos(campo, fecha):
    y, m, d = fecha
    if campo == "month":
        return [MESES[m - 1], MESES[m - 1][:3], f"{m:02d}", str(m)]
    if campo == "day":
        return [f"{d:02d}", str(d)]
    return [str(y)]


def _elegir_opcion(page, campo, fecha):
    """Escoge el valor en una lista desplegable ya abierta."""
    for c in _candidatos(campo, fecha):
        patron = re.compile(rf"^\s*{re.escape(c)}\s*$", re.I)
        for loc in (page.get_by_role("option", name=patron),
                    page.locator(f"#{campo}_menu li").filter(has_text=patron),
                    page.locator("li:visible").filter(has_text=patron)):
            try:
                if visible(loc):
                    loc.first.scroll_into_view_if_needed(timeout=2000)
                    loc.first.click(timeout=3000)
                    return True
            except PWError:
                pass
    return False


def llenar_edad(page, fecha):
    """Llena el formulario de fecha de nacimiento de Epic. True si lo logró."""
    campos = ("month", "day", "year")
    # 1) <select> normales
    selects = page.locator("select:visible")
    if selects.count() >= 3:
        hechos = 0
        for k in range(selects.count()):
            sel = selects.nth(k)
            info = " ".join(filter(None, [sel.get_attribute("id"), sel.get_attribute("name"),
                                          sel.get_attribute("aria-label")])).lower()
            campo = next((c for c in campos if c in info), campos[k] if k < 3 else None)
            if not campo:
                continue
            for c in _candidatos(campo, fecha):
                try:
                    sel.select_option(label=c, timeout=1500)
                    hechos += 1
                    break
                except PWError:
                    try:
                        sel.select_option(value=c, timeout=1500)
                        hechos += 1
                        break
                    except PWError:
                        pass
        return hechos >= 3
    # 2) campos de texto (MM / DD / YYYY)
    entradas = page.locator('input:visible:not([type="hidden"]):not([type="checkbox"])')
    if entradas.count() >= 3:
        y, m, d = fecha
        valores = {"month": f"{m:02d}", "day": f"{d:02d}", "year": str(y)}
        hechos = 0
        for k in range(entradas.count()):
            e = entradas.nth(k)
            info = " ".join(filter(None, [e.get_attribute("id"), e.get_attribute("name"),
                                          e.get_attribute("placeholder"),
                                          e.get_attribute("aria-label")])).lower()
            campo = next((c for c in campos if c in info), None)
            campo = campo or {"mm": "month", "dd": "day", "yyyy": "year"}.get(info.strip())
            if campo:
                e.fill(valores[campo])
                hechos += 1
        if hechos >= 3:
            return True
    # 3) listas desplegables propias de Epic (#month_toggle, combobox, ...)
    hechos = 0
    for orden, campo in enumerate(campos):
        toggle = page.locator(f"#{campo}_toggle")
        if not visible(toggle):
            botones = page.locator('[role="combobox"]:visible, button[aria-haspopup]:visible')
            elegido = None
            for k in range(botones.count()):
                b = botones.nth(k)
                info = " ".join(filter(None, [b.get_attribute("id"),
                                              b.get_attribute("aria-label"),
                                              (b.inner_text() or "")])).lower()
                if campo in info:
                    elegido = b
                    break
            if elegido is None and botones.count() >= 3:
                elegido = botones.nth(orden)
            if elegido is None:
                continue
            toggle = elegido
        try:
            toggle.first.click(timeout=3000) if hasattr(toggle, "first") else toggle.click()
            page.wait_for_timeout(400)
            if _elegir_opcion(page, campo, fecha):
                hechos += 1
            else:
                page.keyboard.press("Escape")
        except PWError:
            pass
        page.wait_for_timeout(300)
    return hechos >= 3


def resolver_edad(page, titulo):
    """Pantalla de 'pon tu fecha de nacimiento'. True si se pasó."""
    fecha = fecha_nacimiento()
    if not fecha:
        log("Epic pide fecha de nacimiento y no la tengo guardada; te la pregunto.")
        fecha = pedir_fecha_nacimiento()
    if fecha:
        try:
            if llenar_edad(page, fecha):
                page.locator('button:has-text("Continue"), #btn_age_continue').first.click(
                    timeout=5000)
                page.wait_for_timeout(2500)
                if not visible(page.locator(SEL_EDAD)):
                    log("  Fecha de nacimiento puesta.")
                    return True
        except PWError as e:
            log(f"  No pude llenar la fecha: {(str(e).splitlines() or [''])[0][:120]}")
    # respaldo: que la pongas tú
    log("  No pude poner la fecha solo; esperando a que la pongas en el navegador.")
    guardar_captura(page, "edad")
    aviso_async(f"Epic pide tu fecha de nacimiento para:\n{titulo}\n\n"
                "No pude llenarla solo. Ponla en la ventana del navegador y pulsa "
                "Continue (tienes 3 minutos).")
    limite = time.time() + 180
    while time.time() < limite:
        page.wait_for_timeout(2000)
        if not visible(page.locator(SEL_EDAD)):
            return True
    return False


def guardar_captura(page, motivo):
    try:
        CAPTURAS.mkdir(parents=True, exist_ok=True)
        viejas = sorted(CAPTURAS.glob("*.png"))
        for v in viejas[:-20]:  # guardar solo las últimas 20
            v.unlink()
        ruta = CAPTURAS / f"{dt.datetime.now():%Y%m%d-%H%M%S}-{motivo}.png"
        page.screenshot(path=str(ruta), timeout=10000)
        log(f"  Captura guardada: {ruta}")
    except Exception:
        pass

# ------------------------------------------------------------------- botones

def boton_compra(page):
    """El botón principal (Get / In Library / Buy Now...) o None."""
    try:
        por_id = page.locator(SEL_COMPRA)
        for k in range(por_id.count()):
            if por_id.nth(k).is_visible():
                return por_id.nth(k)
        for t in TEXTOS_COMPRA:
            patron = re.compile(rf"^\s*{t}\s*$", re.I)
            for loc in (page.get_by_role("button", name=patron),
                        page.locator("button, a[role=button]").filter(has_text=patron)):
                for k in range(loc.count()):
                    b = loc.nth(k)
                    if b.is_visible() and patron.match(" ".join((b.inner_text() or "").split())):
                        return b
    except PWError:
        pass
    return None


def texto_boton(page, titulo=""):
    """Espera el botón de compra pasando edad / avisos. Devuelve (texto, botón)."""
    compra = None
    edad_hecha = False
    limite = time.time() + 60
    while time.time() < limite:
        compra = boton_compra(page)
        if compra is not None:
            break
        if not edad_hecha and visible(page.locator(SEL_EDAD)):
            edad_hecha = True
            if not resolver_edad(page, titulo or page.url):
                raise RuntimeError("no se pudo pasar la pantalla de fecha de nacimiento")
            limite = time.time() + 40
            continue
        cont = page.locator(SEL_CONTINUE)  # aviso de contenido maduro, etc.
        if visible(cont):
            try:
                cont.first.click(timeout=3000)
            except PWError:
                pass
        page.wait_for_timeout(1000)
    else:
        guardar_captura(page, "sin-boton")
        raise RuntimeError("no apareció el botón Get (revisa la captura en 'capturas')")
    texto = ""
    for _ in range(30):
        try:
            texto = " ".join((compra.inner_text() or "").split()).lower()
        except PWError:
            compra = boton_compra(page) or compra
        if texto and "loading" not in texto:
            break
        page.wait_for_timeout(500)
    return texto, compra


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
    page.wait_for_timeout(1500)
    titulo = (page.title() or url).split(" | ")[0].strip() or url
    texto, boton = texto_boton(page, titulo)

    if "in library" in texto or "owned" in texto or "in your library" in texto:
        return titulo, "ya lo tenías"
    if "base game" in texto:
        return titulo, "requiere el juego base"
    if texto not in ("get", "get free"):
        return titulo, f"omitido (botón: '{texto}')"  # nunca compra nada de paga

    if not sesion_activa(page, 10):
        guardar_captura(page, "sin-sesion")
        guardar_estado(sesion_ok=False)
        return titulo, ("error: en esta página Epic muestra la sesión cerrada "
                        "('Sign in'); vuelve a 'Iniciar sesión'")
    boton.scroll_into_view_if_needed(timeout=5000)
    boton.click()
    if not abrir_checkout(page):
        if "in library" in texto_boton(page)[0]:
            return titulo, "reclamado"
        return titulo, "error: no se abrió la ventana de pedido"

    fr = page.frame_locator(SEL_IFRAME)
    pedir = fr.locator('button:has-text("Place Order"):not(:has(.payment-loading--loading))')
    try:
        pedir.wait_for(timeout=60000)
    except PWTimeout:
        guardar_captura(page, "sin-place-order")
        return titulo, "error: no apareció 'Place Order'"
    page.wait_for_timeout(800)
    pedir.click()
    try:
        fr.locator('button:has-text("I Accept")').click(timeout=4000)
    except (PWTimeout, PWError):
        pass

    ok, detalle = esperar_resultado(page, fr, titulo)
    if not ok:
        guardar_captura(page, "pedido")
    if ok:
        return titulo, "reclamado"
    # comprobación final: recargar y ver si ya está en la biblioteca
    page.goto(url, wait_until="domcontentloaded")
    if "in library" in texto_boton(page)[0]:
        return titulo, "reclamado"
    return titulo, f"error: {detalle}"

# ------------------------------------------------------- sesión: entrar/salir

def borrar_perfil():
    """Borra la sesión guardada (cookies del perfil del navegador)."""
    for _ in range(10):  # el navegador puede tardar en soltar los archivos
        try:
            if PERFIL.exists():
                shutil.rmtree(PERFIL)
            return True
        except OSError:
            time.sleep(1)
    return False


def comando_login():
    """Iniciar sesión, o cambiar de cuenta si ya hay una."""
    with sync_playwright() as p:
        ctx = abrir_navegador(p)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            logueado = hay_sesion(page)
            cuenta = cuenta_actual(page) if logueado else None
        finally:
            try:
                ctx.close()
            except Exception:
                pass
    if logueado:
        r = aviso(f"Ya tienes sesión iniciada como:\n\n    {cuenta}\n\n"
                  "¿Quieres cambiar de cuenta?", MB_YESNO | MB_INFO)
        if r != IDYES:
            return
        log("Cambiando de cuenta: borrando la sesión anterior.")
        if not borrar_perfil():
            aviso("No pude borrar la sesión anterior (¿el navegador sigue abierto?).", MB_ERR)
            return
        guardar_estado(cuenta=None, sesion_ok=False)
    _resultado_login(login_manual())


def _resultado_login(ok):
    if ok:
        aviso(f"Listo, sesión iniciada como:\n\n    {cargar_estado().get('cuenta', '?')}\n\n"
              "Ya puedo reclamar los juegos gratis por ti.")
    else:
        aviso("No quedó la sesión iniciada.\n\n"
              "Asegúrate de marcar 'Remember me' al iniciar sesión y de cerrar la "
              "ventana del navegador solo cuando ya veas la tienda.", MB_WARN)


def comando_logout():
    cuenta = cargar_estado().get("cuenta")
    if borrar_perfil():
        guardar_estado(cuenta=None, sesion_ok=False, sesion_caduco=None)
        log(f"Sesión cerrada ({cuenta or 'sin cuenta'}).")
        aviso("Sesión cerrada. Se borró la sesión de Epic guardada en esta PC."
              + (f"\n(Cuenta: {cuenta})" if cuenta else ""))
    else:
        aviso("No pude borrar la sesión (¿el navegador sigue abierto?).\n"
              "Ciérralo e inténtalo otra vez.", MB_ERR)

# ------------------------------------------------------------------ ejecución

def comando_reclamar():
    guardar_estado(trabajando="Reclamando juegos gratis…")
    try:
        _reclamar_todo()
    finally:
        guardar_estado(trabajando=None)


def _reclamar_todo():
    log("===== Inicio =====")
    hist = cargar_hist()
    resultados = []
    with sync_playwright() as p:
        ctx = abrir_navegador(p)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        logueado = hay_sesion(page)
        if not logueado:
            ctx.close()
            if AUTO and not preguntar_login_auto():
                return
            if not login_manual():
                _resultado_login(False)
                return
            ctx = abrir_navegador(p)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            if not hay_sesion(page):
                ctx.close()
                _resultado_login(False)
                return
        try:
            usuario = cuenta_actual(page)
            log(f"Cuenta: {usuario}")
            urls = juegos_gratis(page)
            log(f"Juegos gratis ahorita: {len(urls)}")
            for url in urls:
                try:
                    titulo, estado = reclamar(page, url)
                except Exception as e:
                    linea = (str(e).splitlines() or [""])[0][:150]
                    titulo = url.rstrip("/").split("/")[-1].replace("-", " ").title()
                    estado = f"error: {linea}"
                    guardar_captura(page, "error")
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

    guardar_estado(ultima_revision=ahora())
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



# ----------------------------------------------------------------------- menú

def _lanzar(arg):
    """Corre una acción en otro proceso para que el menú no se congele."""
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, arg]
    else:
        cmd = [sys.executable, str(Path(__file__).resolve()), arg]
    subprocess.Popen(cmd, creationflags=NO_WINDOW)


def menu():
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.title(APP)
    root.resizable(False, False)
    marco = tk.Frame(root, padx=18, pady=14)
    marco.pack()

    tk.Label(marco, text="EpicClaimer", font=("Segoe UI", 15, "bold")).pack(anchor="w")
    tk.Label(marco, text="Reclama solo los juegos gratis de Epic Games Store",
             font=("Segoe UI", 9), fg="#555").pack(anchor="w", pady=(0, 10))
    lbl_cuenta = tk.Label(marco, font=("Segoe UI", 10), justify="left")
    lbl_cuenta.pack(anchor="w")
    lbl_info = tk.Label(marco, font=("Segoe UI", 9), fg="#555", justify="left")
    lbl_info.pack(anchor="w", pady=(2, 4))
    lbl_trabajo = tk.Label(marco, font=("Segoe UI", 9, "bold"), fg="#1f4fbf",
                           justify="left", wraplength=300)
    lbl_trabajo.pack(anchor="w", pady=(0, 8))

    def boton(texto, accion):
        b = tk.Button(marco, text=texto, width=34, font=("Segoe UI", 10), command=accion)
        b.pack(pady=3)
        return b

    def cerrar_sesion():
        if messagebox.askyesno(APP, "¿Cerrar sesión de Epic en esta PC?\n"
                                    "Tendrás que volver a iniciar sesión para reclamar juegos."):
            _lanzar("--logout")

    tarea_cache = [tarea_existe()]  # schtasks es lento: no consultarlo cada 3 s

    def alternar_tarea():
        msg = desinstalar_tarea() if tarea_existe() else instalar_tarea()
        tarea_cache[0] = tarea_existe()
        messagebox.showinfo(APP, msg)
        refrescar()

    def ver_registro():
        if LOG.exists() and ES_WIN:
            os.startfile(LOG)
        else:
            messagebox.showinfo(APP, "Todavía no hay registro.")

    instalados = navegadores_instalados() or ["chrome"]
    nombres = {NAVEGADORES[k][0]: k for k in instalados}
    fila = tk.Frame(marco)
    fila.pack(fill="x", pady=(0, 8))
    tk.Label(fila, text="Navegador:", font=("Segoe UI", 10)).pack(side="left")
    var_nav = tk.StringVar(value=NAVEGADORES[navegador_elegido()][0])

    def cambiar_navegador(nombre):
        clave = nombres[nombre]
        if clave == cargar_estado().get("navegador"):
            return
        guardar_estado(navegador=clave, cuenta=None, sesion_ok=False)
        log(f"Navegador elegido: {nombre}")
        messagebox.showinfo(APP, f"Ahora usaré {nombre}.\n\n"
                                 "Cada navegador guarda su propia sesión: si es la primera vez "
                                 "con este, pulsa 'Iniciar sesión'.")
        refrescar()

    opt = tk.OptionMenu(fila, var_nav, *nombres, command=cambiar_navegador)
    opt.config(font=("Segoe UI", 10), width=16)
    opt.pack(side="left", padx=6)

    boton("Reclamar juegos gratis ahora", lambda: _lanzar("--reclamar"))
    btn_login = boton("Iniciar sesión", lambda: _lanzar("--login"))
    btn_logout = boton("Cerrar sesión", cerrar_sesion)
    btn_tarea = boton("", alternar_tarea)
    boton("Fecha de nacimiento (para juegos +18)", lambda: _lanzar("--fecha"))
    boton("Ver registro", ver_registro)

    def refrescar():
        e = cargar_estado()
        cuenta = e.get("cuenta")
        if cuenta and e.get("sesion_ok", True):
            lbl_cuenta.config(text=f"✔ Sesión iniciada: {cuenta}", fg="#1a7f37")
            btn_login.config(text="Cambiar de cuenta")
            btn_logout.config(state="normal")
        elif cuenta:
            lbl_cuenta.config(text=f"⚠ La sesión de {cuenta} caducó.\n"
                                   "   Pulsa 'Iniciar sesión' para volver a entrar.", fg="#b35900")
            btn_login.config(text="Iniciar sesión")
            btn_logout.config(state="normal")
        else:
            lbl_cuenta.config(text="✖ Sin sesión: pulsa 'Iniciar sesión'.", fg="#b42318")
            btn_login.config(text="Iniciar sesión")
            btn_logout.config(state="disabled")
        trabajo = e.get("trabajando")
        lbl_trabajo.config(text=f"⏳ {trabajo}" if trabajo else "")
        hay_tarea = tarea_cache[0]
        btn_tarea.config(text=("Desactivar" if hay_tarea else "Activar") + " tarea diaria")
        lbl_info.config(text=f"Última revisión: {e.get('ultima_revision') or 'nunca'}\n"
                             f"Tarea diaria ({HORA_TAREA}): {'activa' if hay_tarea else 'apagada'}")

    def ciclo():
        refrescar()
        root.after(3000, ciclo)

    if "navegador" not in cargar_estado():
        guardar_estado(navegador=navegador_elegido())
    if not una_instancia():  # si no hay ningún proceso trabajando, limpiar aviso viejo
        pass
    else:
        guardar_estado(trabajando=None)
        if _MUTEX:
            ctypes.windll.kernel32.CloseHandle(_MUTEX)
    ciclo()
    if ES_WIN and not tarea_cache[0] and not cargar_estado().get("pregunto_tarea"):
        guardar_estado(pregunto_tarea=True)
        root.after(300, lambda: messagebox.askyesno(
            APP, f"¿Quieres que se ejecute solo todos los días a las {HORA_TAREA}?\n"
                 "(Si la PC está apagada a esa hora, corre en cuanto la prendas.)")
            and alternar_tarea())
    root.mainloop()

# ------------------------------------------------------------------------ main

def main():
    BASE.mkdir(parents=True, exist_ok=True)
    try:
        if LOG.exists() and LOG.stat().st_size > 1_000_000:
            LOG.unlink()
    except OSError:
        pass

    args = set(sys.argv[1:])
    if "--desinstalar" in args:
        aviso(desinstalar_tarea())
        return
    if "--instalar" in args:
        aviso(instalar_tarea())
        return
    acciones = {"--auto": comando_reclamar, "--reclamar": comando_reclamar,
                "--login": comando_login, "--logout": comando_logout,
                "--fecha": pedir_fecha_nacimiento}
    accion = next((f for a, f in acciones.items() if a in args), None)
    if accion is None:
        menu()
        return
    if not una_instancia():
        log("Ya hay otra ejecución abierta; salgo.")
        if not AUTO:
            ocupado = cargar_estado().get("trabajando") or "Ya hay una tarea en curso."
            aviso(f"EpicClaimer está ocupado:\n\n{ocupado}\n\n"
                  "Espera a que termine e inténtalo otra vez.", MB_WARN)
        return
    accion()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log("ERROR:\n" + traceback.format_exc())
        aviso(f"Algo falló:\n{e}\n\nRevisa el registro:\n{LOG}", MB_ERR, 300 if AUTO else 0)
