# EpicClaimer

App local para Windows (.exe) que reclama automáticamente los juegos gratis de Epic Games Store en tu cuenta.

## Cómo funciona
- Python + Playwright usando **Edge** instalado (`channel="msedge"`, respaldo Chrome). No descarga navegadores.
- Perfil persistente en `%LOCALAPPDATA%\EpicClaimer\perfil\` → inicias sesión una vez y se queda guardada.
- Lee los juegos con "Free Now" de `https://store.epicgames.com/en-US/free-games` (respaldo: API `freeGamesPromotions`).
- Por cada juego: si el botón dice **Get** → Get → Place Order → espera "Thanks for your order!". Nunca hace clic en "Buy Now".
- Si sale captcha (hCaptcha), avisa y espera 10 min a que lo resuelvas a mano.
- Tarea programada diaria a las 10:15 (con `StartWhenAvailable`), creada con `schtasks /XML`.

## Archivos
| Archivo | Qué es |
|---|---|
| `epic_claimer.py` | Todo el programa |
| `requirements.txt` | Dependencias (playwright) |
| `build.bat` | Crea venv, instala y compila `dist\EpicClaimer.exe` con PyInstaller |

## Compilar
```bat
build.bat
```
Resultado: `dist\EpicClaimer.exe`

## Correr sin compilar (pruebas)
```bat
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python epic_claimer.py
```

## Argumentos
| Comando | Acción |
|---|---|
| `EpicClaimer.exe` | Revisa y reclama (pide login la 1a vez, ofrece crear la tarea diaria) |
| `EpicClaimer.exe --instalar` | Crea la tarea diaria |
| `EpicClaimer.exe --desinstalar` | Borra la tarea diaria |
| `EpicClaimer.exe --auto` | Modo silencioso (lo usa la tarea) |

## Datos
`%LOCALAPPDATA%\EpicClaimer\`
- `registro.txt` — log de cada ejecución
- `historial.json` — juegos reclamados
- `perfil\` — sesión del navegador

## Selectores clave (si Epic cambia su página, ajustar aquí)
- Sesión: `egs-navigation[isloggedin="true"]`
- Tarjetas gratis: `a:has(span:text-is("Free Now"))`
- Botón compra: `button[data-testid="purchase-cta-button"]`
- Checkout: `#webPurchaseContainer iframe` → `button:has-text("Place Order")`
- Éxito: `text=Thanks for your order!`
- Captcha: `#h_captcha_challenge_checkout_free_prod iframe`, `.h_captcha_challenge iframe`

## Pendiente / ideas
- Probar en Windows real (no se ha probado el flujo completo contra la tienda).
- Icono de bandeja (tray) opcional.
