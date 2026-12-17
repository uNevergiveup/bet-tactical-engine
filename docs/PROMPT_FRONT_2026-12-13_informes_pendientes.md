# Prompt para la consola (`bet-console`) · «Informe guardado» solo si hay informe de verdad

Copia desde aquí hacia abajo y pégalo en la sesión de `bet-console`.

---

En «Research de cada prefinalista», tras pulsar «Crear encargos de research», la pantalla marca cada partido con la insignia verde **«✓ Informe guardado»** y dice «4 de 4 informes guardados» **aunque el usuario no ha pegado nada**. Es un fallo de la pantalla: `hour-batch-research` crea por cada partido un archivo de respuesta con solo la cabecera y esta plantilla:

```
<!-- PREMATCH: INFORME PENDIENTE -->
<!-- Pega debajo el texto o exportación de Google Docs / Gemini Deep Research (conserva las cabeceras de arriba) -->
```

La consola cuenta que el archivo existe, no que tenga contenido.

## Criterio correcto (un solo criterio, sin cálculo propio)
- Una respuesta **está pendiente** si el archivo `events/<FIXTURE_ID>/research/responses/gemini_<EVENT_ID>_<mode>.md` contiene la cadena `<!-- PREMATCH: INFORME PENDIENTE -->`. Cuando el usuario pega el informe (`llm-import --stage research`), el backend sustituye esa plantilla y la cadena desaparece.
- El backend ya lo cuenta así (cambio del 2026-12-13 en `_batch_state` de `prematch_console.py`): el estado del lote trae
  - `research_requests`: encargos creados,
  - `research_responses`: informes **con contenido** (sin plantilla),
  - `research_pending`: archivos que solo tienen la plantilla.
  Antes `research_responses` incluía las plantillas.

## Qué cambiar en el front
1. El texto «N de M informes guardados» debe usar `research_responses` frente a `research_requests` del estado del lote. Con los encargos recién creados debe decir «0 de 4 informes guardados».
2. La insignia por partido:
   - **Sin informe pegado** (plantilla): gris «Pendiente de pegar», sin check verde.
   - **Con informe pegado**: verde «✓ Informe guardado».
   Si hoy la insignia sale de comprobar que el archivo existe, cámbiala por la comprobación de la plantilla anterior (o pide al backend un campo por partido; no lo calcules tú con heurísticas propias).
3. Tras «Guardar respuesta» con texto, la insignia pasa a verde y el contador sube.
4. La etiqueta de necesidad de Gemini (`OPCIONAL`, `OBLIGATORIA`, `NO_NECESARIA`) no cambia; es independiente de si hay informe.

## Criterio de hecho
- Recién creados los encargos: «0 de N informes guardados» y todas las filas en «Pendiente de pegar».
- Pegar y guardar un informe en un partido: ese partido pasa a «✓ Informe guardado» y el contador marca 1 de N.
- Corridas antiguas sin `research_pending` en el estado: no falles; trata el campo ausente como 0.
