# Encargo de web: todos los picks abiertos con su etiqueta (2027-01-02)

Carpeta: `bet-public`. Contrato: sección 8 de `docs/CONTRATO_2027-01-02_fija_del_dia.md` del motor.

Antonio quiere ver en «Picks abiertos» todos los picks principales con análisis final guardado. La exportación 1.4 del motor
ya los manda, con tres campos nuevos en `abiertos[].pick`: `etiqueta`, `etiqueta_texto` y `fija_cierre_utc`. Los tres
pueden faltar o venir en `null` (JSON anteriores): en ese caso la fila se ve como hoy.

## Qué hay que cambiar

1. `src/types.ts`: los tres campos, opcionales. `etiqueta`: `FIJA_DIA | FIJA_POR_DECIDIR | EN_PAPEL`. El freno es
   interno de la consola: no llega en el JSON y no se menciona en la web.
2. `src/Abiertos.tsx`, en cada fila: `etiqueta_texto` siempre visible, sin desplegar, en escritorio y en móvil. `FIJA_DIA`
   destaca; los demás van neutros. No uses verde ni rojo, que significan ganado y perdido. «Por empezar» y «Pendiente de
   resultado» se quedan.
3. Con `FIJA_POR_DECIDIR`, añade la hora de Madrid: «Se decide a las 11:50». Si esa hora ya pasó: «Se decidió a las 11:50; se
   verá en la próxima actualización». La web es estática y no sabe cuál salió.
4. **No pliegues los picks abiertos.** Hoy, dentro de cada lote solo se ve el de mayor puntuación y los demás quedan detrás
   de «Ver los otros picks del lote». En esta página tienen que verse todos desde el principio, también la fija cuando no
   sea el de mayor puntuación. El historial sigue plegando como ahora.
5. Una frase breve en la cabecera de la página que explique que la fija decide cuál se juega, y que los demás se enseñan
   igual. Revisa que ningún texto de la web siga diciendo que solo se publican los que se juegan.

## Límites

- La web no calcula ninguna etiqueta. Nada interno en pantalla. Sin dependencias nuevas.
- No toques el motor, la consola, el ledger ni `public/data/historial.json`. Para probar, usa una copia del JSON fuera de
  `public/data` con las tres etiquetas inventadas.
- Sin commit, push ni publicación: los decide Antonio con «Publicar» y el commit de la web.

## Hecho cuando

Compila, las tres etiquetas se ven bien en escritorio y móvil, un JSON antiguo sin etiquetas se ve como hoy salvo el plegado,
y todos los picks de un lote con tres o más aparecen sin pulsar nada.
