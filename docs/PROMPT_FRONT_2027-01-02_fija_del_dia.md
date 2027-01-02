# Encargo de consola: fija del día (2027-01-02)

Carpeta: `/Users/antonio/Projects/bet-console`. Modelo: Sonnet 5.6, esfuerzo medio. Aprobado por Antonio el 2027-01-02.
Contrato y reglas: `docs/CONTRATO_2027-01-02_fija_del_dia.md` del motor. Datos de ejemplo:
`docs/EJEMPLO_2027-01-02_fija_del_dia.json` (salida real de `picks-list`, con partidos inventados, en cuatro momentos).

## Qué cambia para el usuario

Desde la fecha de inicio solo un pick al día suma o resta 1 unidad: la fija. Los demás van en papel. Hoy la función está
**apagada** (`fija_dia.estado = INACTIVA`) y con ella apagada la pantalla de Picks debe verse **igual que ahora**.

## Qué hay que pintar (solo con `fija_dia.activa_desde` y la función en marcha)

1. **Bloque «Fija de hoy»**, arriba en Picks: partido, mercado, selección, cuota, probabilidad y nº de candidatos.
   - `PROVISIONAL`: «Provisional. Puede cambiar hasta las HH:MM». No puede parecer definitiva.
   - `CERRADA`: «Cerrada a las HH:MM». Si `descartada_despues`, aviso: «Un análisis posterior la descartó, pero sigue
     contando». Con `resultado`, su resultado y unidades; `RETIRADA`: «La casa la retiró: 0 u».
   - `SIN_FIJA`: «Hoy todavía no hay fija. Sale cuando guardes el análisis final de un partido».
   - `INACTIVA` con `activa_desde` futura: «La fija del día empieza el DD/MM».
   - Con `balance.v2.carril` en `PAUSADO` o `RETENIDO`: la fija se ve, pero a 0 u y con el aviso de freno que ya existe.
2. **Tarjeta de cada partido** (`matches[].pick_jugable`): con `unidades: 1` y `fija`, destacada como fija. Con
   `papel_motivo`, etiqueta «En papel, no suma», sin «1 u» ni aspecto de apuesta: `FUERA_DE_FIJA` = «Hay otro pick más
   probable hoy»; `GUARDADO_TARDE` = «Guardado después de cerrar la fija». No uses `es_apuesta` para decidir si suma: en la
   serie `v2` manda `pick_jugable.unidades`. El botón de registrar apuesta sigue disponible; el motor ya avisa.
3. **Cada lote** (`lotes[].fija_lote`): su fija con «Fija del lote, en papel», provisional o cerrada. Sustituye al bloque
   «Mayor puntuación» solo en los lotes que traigan `fija_lote`; en los anteriores se queda el actual.
4. **Balance** (`balance`): v1 («todos los picks, hasta el DD/MM»), v2 («solo la fija, desde el DD/MM») y total. El freno
   que se enseña y se reactiva es `respaldo.carril`, que ya es siempre el que manda.
5. Cuentas de la pantalla que sumen unidades en el front (por ejemplo `Carril.tsx`): en la serie `v2` solo suma la fija.
   Revisa también los resúmenes por día y el texto para redes, para que ninguno cuente como apostado un pick en papel.

Horas siempre en hora de Madrid. La jornada va de 12:00 a 04:00: un partido a la 01:00 es del día anterior; usa
`fijas_dia[].jornada`, no la fecha del partido.

## Límites

- La consola no calcula nada: ni elige la fija, ni la hora de cierre, ni el balance.
- El servidor ya pasa `data` entero; en principio no hace falta ningún endpoint nuevo. Si hace falta, dilo antes.
- **Hay cambios sin commit de otros hilos** en `web/src` y `server/src` (Subir alineación, Mayor puntuación, clasificación
  por día). No los reviertas ni los pises.
- No toques el motor, `config/fija_dia.json` ni el ledger. Para ver la función encendida usa el JSON de ejemplo como
  respuesta simulada, no la configuración real.
- Sin dependencias nuevas, sin commit, push ni despliegue. Móvil incluido.

## Terminado cuando

- Con los datos reales de hoy (apagada) Picks se ve igual que antes, sin errores de consola del navegador.
- Con cada uno de los cuatro momentos del ejemplo se ve lo descrito arriba, en escritorio y en móvil.
- `npm run typecheck`, `npm test` y `npm run build` pasan (lanzados a la vez). Resumen final: qué cambió, archivos, cómo
  probarlo a mano y qué queda sin verificar.
