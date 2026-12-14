# EpicClaimer

App local para Windows (.exe) que reclama automáticamente los juegos gratis de Epic Games Store en tu cuenta.

## Cómo funciona
- Python + Playwright usando tu navegador instalado: **Chrome** por defecto; se puede cambiar en el menú a Edge, Brave o Vivaldi. No descarga navegadores.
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

## Menú
Al abrir `EpicClaimer.exe` sin argumentos aparece una ventana con:
- **Navegador**: Chrome, Edge, Brave o Vivaldi (solo muestra los que tienes instalados). Cada uno guarda su propia sesión.
- Estado de la cuenta: **✔ Sesión iniciada: TuNombre**, **⚠ La sesión caducó** o **✖ Sin sesión**.
- **Reclamar juegos gratis ahora**
- **Iniciar sesión / Cambiar de cuenta**: abre una ventana NORMAL de tu navegador (sin control de la app, porque Epic bloquea el login en navegadores automatizados con "Incorrect response"). Inicias sesión, marcas **Remember me** y cierras la ventana; la app revisa que la sesión quedó guardada. Nunca guarda tu contraseña.
- **Cerrar sesión**: borra la sesión guardada en esta PC.
- **Activar / Desactivar tarea diaria**
- **Fecha de nacimiento (para juegos +18)**: se pide una vez y se usa para llenar sola la pantalla de edad de Epic.
- **Ver registro**

## Sesión caducada
Si Epic cierra tu sesión, la tarea diaria lo detecta, lo anota en el registro y te pregunta
"¿Quieres iniciar sesión ahora?" (la ventana se cierra sola a los 15 min si no estás).
El menú muestra el aviso **⚠ La sesión de … caducó** hasta que vuelvas a entrar.

## Argumentos
| Comando | Acción |
|---|---|
| `EpicClaimer.exe` | Abre el menú (la 1a vez ofrece crear la tarea diaria) |
| `EpicClaimer.exe --reclamar` | Revisa y reclama ahora |
| `EpicClaimer.exe --login` | Iniciar sesión / cambiar de cuenta |
| `EpicClaimer.exe --logout` | Cerrar sesión (borra `perfil\`) |
| `EpicClaimer.exe --instalar` | Crea la tarea diaria |
| `EpicClaimer.exe --desinstalar` | Borra la tarea diaria |
| `EpicClaimer.exe --auto` | Modo silencioso (lo usa la tarea) |

## Datos
`%LOCALAPPDATA%\EpicClaimer\`
- `registro.txt` — log de cada ejecución
- `historial.json` — juegos reclamados
- `perfil\` — sesión del navegador
- `estado.json` — cuenta, sesión, navegador, fecha de nacimiento, última revisión
- `capturas\` — foto de la página cuando algo falla (últimas 20)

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
- Opcional: guardar correo/contraseña en el Administrador de credenciales de Windows para autollenar el login.
