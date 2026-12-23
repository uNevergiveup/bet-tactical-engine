# Prompt para el front: rediseño limpio de la pantalla de picks (2026-12-14)

Objetivo: la pantalla «Día» tiene que responder en 5 segundos **«¿qué juego hoy?»**. Todo lo demás (trazabilidad, secundarios, estadísticas del carril) existe, pero no compite por la atención. No cambies datos ni lógica: solo presentación. El JSON es el mismo de `picks-list --json`.

## Estilo
- Estilo «resumen ejecutivo» tipo bento: fondo gris muy claro (`#F5F6FA`), tarjetas blancas con radio 16–20 px, sombra suave (`0 1px 3px rgb(0 0 0 / .06)`), mucho aire (padding 24 px, separación 16–24 px).
- **Un solo color de acento** (azul pizarra, p. ej. `#3B5B8C`). Verde / ámbar / rojo solo como **punto o texto pequeño de estado**, nunca como fondo ni borde grueso de tarjeta.
- Tipografía: una sans (Inter o similar) para texto y **cifras en tabular/monoespaciada** (JetBrains Mono / `font-variant-numeric: tabular-nums`). Cifra grande, etiqueta pequeña gris debajo.
- Máximo 3 pesos visuales por pantalla: cifra grande, título, texto secundario gris. Nada de MAYÚSCULAS en bloques largos ni códigos internos (`ANCLA+CONTEXTO_DEL_CIERRE`, `MOTOR_SIN_CALIBRAR`) a la vista: van en el detalle.
- Componentes recomendados: Tremor o shadcn/ui (Card, Tabs, Badge, Accordion/Collapsible, Sheet para el detalle).

## Estructura
### Barra superior (una línea, discreta)
Fecha con ‹ › y «Hoy», selector de casa, y a la derecha «Actualizado hh:mm» + un único botón principal «Actualizar». «Traer resultados» y los checkboxes («Cierres anteriores», «Ver cerrados») van a un menú «⋯» o a un popover de filtros.

### Pestañas
`Hoy` · `Todos los picks` · `Carril y estadísticas` · `Histórico`

### Pestaña «Hoy» (la única que se ve al entrar)
1. **Fila de 4 KPI** (tarjetas pequeñas, como el ejemplo de resumen ejecutivo):
   - Respaldo: `acierto %` grande, debajo «exige X %» (verde si acierto ≥ exige, rojo si no, en texto pequeño).
   - Saldo del carril: `±N u`, debajo «caída N de 6 u».
   - CLV medio: `+0,7 %`, debajo «n = 5».
   - Estado del carril: «Jugable» o «En pausa» con un punto de color. Si está en pausa, tooltip/linea: «La caída llegó al freno de 6 u: el respaldo vuelve a papel hasta la revisión».
   Datos: `respaldo.acierto`, `respaldo.exige`, `respaldo.clv_medio`, `respaldo.clv_n`, `respaldo.carril` (`balance_units`, `drawdown_units`, `stop_loss_units`). **En pausa = `drawdown_units >= stop_loss_units`.** Quita el recuadro rojo grande actual.
2. **Tarjeta «Mejor del día»** (una sola, la más grande): partido, hora, mercado legible («Más de 0,5 goles · 1.ª parte»), cuota y la puntuación en grande, nivel como punto de color. Un botón «Registrar apuesta» **solo si el carril está jugable**; si está en pausa, el botón se sustituye por la etiqueta gris «En papel (carril en pausa)».
3. **Lista compacta de partidos** (una fila por partido, tipo tabla limpia): hora · partido · liga · top pick (mercado + cuota) · puntuación · estado (✓ ✕ ∅ / pendiente). Ordenada por `ranking_dia`. Sin colores de fondo, solo el punto de nivel.
   - Al pulsar una fila se abre un **panel lateral (Sheet)** con el detalle del partido: top pick con sus ajustes traducidos a texto, respaldo, secundario (marcado «papel»), propuesta del motor, veredicto de valor y la trazabilidad plegada. Ahí van los botones ✓ ✕ ∅ y «Confirmar».
4. Contador del día («acierto del día ✓ 0 ✕ 0 · 6 sin marcar») como una línea pequeña encima de la lista, no como tarjeta.

### Pestaña «Todos los picks»
La vista actual con todas las secciones, pero con filtros tipo chips (Veredicto de valor, Respaldo, Secundario, Motor) en vez de las 4 píldoras de colores. Por defecto filtrado a «Respaldo».

### Pestaña «Carril y estadísticas»
Lo que hoy está en el recuadro rojo, ampliado: saldo acumulado del respaldo en un **gráfico de línea** (como «Evolución de facturación»), con una línea horizontal en el freno (máximo − 6 u); acierto vs exigido por casa (Bwin / YoSports) como barras de progreso horizontales (como «Pulso del negocio»); CLV; acierto por nivel del ranking (`picks-ranking-report`).

## Textos
- «El nivel mide fiabilidad, no valor…» pasa a un icono ⓘ junto a «Mejor del día».
- Todo en la casa activa («YoSports»), como hasta ahora.

## Lo que no cambia
Ningún dato, cálculo ni regla. Solo el respaldo es apuesta; el secundario sigue en papel; el ranking sigue siendo fiabilidad, no valor.
