## SerpApi · servicio diario

El flujo en main consulta solo el plan gratuito de 250 búsquedas con una reserva de quince y un máximo de ocho peticiones por día de Ámsterdam. Se consulta el saldo antes del único lote. Los reintentos de entrega reutilizan el informe cifrado. Si ya se intentó recoger precios y falta el informe, se detiene el proceso hasta el día siguiente. El navegador permanece desactivado. Se requieren SERPAPI_KEY, el puente privado y la caché histórica. Si faltan, se conserva la publicación anterior.

La muestra prioriza los dos fines de semana activos más próximos y rota el resto según antigüedad, festivos y movimiento de precios. Agrupa AMS y RTM por fecha. Un aeropuerto omitido se marca parcial. Los precios de calendario sin hora no se usan como ofertas. Los informes privados no se suben como artefactos públicos. La integración de código no inicia búsquedas. El saldo efectivo toma el menor entre el proveedor y el contador persistente. El miércoles se contrasta una búsqueda individual dentro del límite diario cuando hay margen. El puente privado guarda dos generaciones verificadas de SQLite y las observaciones para reintentos sin acceder al proveedor. Antes de rotar el token del puente, restaurar una copia con la clave vigente y volver a cifrarla con la nueva. El envío se limita a la ventana de 13 a 17 h. El detalle del rastreo directo y sus frecuencias que sigue corresponde al sistema anterior.

# Weekend Flight Bot

Informe diario de vuelos directos entre AMS/RTM y BCN, con histórico SQLite y envío por Gmail SMTP.

## Búsqueda y filtros actuales

- **Horizonte de seguimiento de 300 días (~10 meses)**, limitado al inicio de la rutina familiar si todavía no ha empezado. Todas las semanas quedan en el radar, pero no se consultan todas a diario.
- **Seguimiento diario** de las primeras 8 semanas familiares (incluso antes de febrero de 2027) y de los fines de semana a <=8 semanas vista; **tres comprobaciones semanales** entre 9 y 20 semanas y **dos semanales** de 21 semanas hasta el final del horizonte.
- El reparto por días de la semana es determinista y escalonado por fin de semana. Los precios que no se han comprobado hoy se etiquetan como históricos con fecha, nunca como ofertas actuales.
- Viajes semanales anclados en el sábado: normalmente ida jueves/viernes y vuelta domingo/lunes.
- Ida en jueves laborable desde las 17:00; viernes laborable antes de las 08:00 o desde las 15:30. Resto de días laborables, después de las 17:00.
- Vuelta el domingo desde las 16:00. El lunes laborable se permite aterrizar en NL antes de las 09:00 o salir de BCN desde las 17:00.
- **Festivos NCIA**: salida y regreso a cualquier hora del día festivo; si el viernes y días anteriores son consecutivamente festivos, añadir el laborable inmediatamente anterior desde las 17:00. Si el lunes y días siguientes son festivos, añadir el primer laborable siguiente con llegada antes de las 09:00 o salida desde las 17:00. Se siguen buscando opciones de viaje más corto. Viernes–domingo se admite si el viernes es festivo (se excluye en fines de semana ordinarios).
- La generación de fechas, filtrado de vuelos, muestreo lejano e informe familiar comparten estas reglas. No se puntúan transporte al aeropuerto ni conexiones terrestres; AMS y RTM no reciben prioridades distintas.
- Vueling y Transavia; KLM también en búsquedas habituales y lejanas en rutas con AMS.
- Cada ruta y fecha se consulta una sola vez por ejecución. El aprendizaje lejano reutiliza los resultados operativos; no abre una segunda sesión de Google Flights para repetir consultas. Las estancias con festivos lejanos solo se consultan cuando toca comprobar una semana afectada.
- Un fallo de consulta o una página sin bloques reconocibles significa disponibilidad sin verificar. Una página con vuelos reconocidos, todos descartados, significa sin opciones que cumplan los filtros.

El informe comienza con los ocho fines de semana de seguimiento diario, agrupados por mes y fin de semana. Cada alternativa muestra ida y vuelta con aeropuerto, aerolínea, hora de salida/llegada y precio; indica las fechas de TT/permiso orientativas. Los lunes con llegada antes de las 09:00 no consumen TT en el modelo; el viernes de salida antes de las 08:00 puede requerir TT o permiso parcial. La comparación de estancias de dos fines de semana muestra claramente TT separado, TT unido y diferencia neta. El radar lejano presenta cada fin de semana bajo su mes, con último precio observado y fecha de consulta (o primera comprobación pendiente, sin inferir que no hay vuelos). Las oportunidades lejanas se agrupan por meses y por fin de semana, evitando duplicados. El presupuesto mensual está al final y muestra fines de semana con precio observado sobre todos los fines de semana del mes incluidos en el horizonte; un subtotal parcial no se presenta como presupuesto mensual completo. El histórico de precios de los fines de semana individuales excluye estancias que unen dos fines de semana. Las tablas detalladas se limitan a fechas cercanas para evitar correos excesivamente largos.

Las valoraciones describen la distancia al mínimo observado; no predicen precios ni recomiendan comprar. Se necesitan al menos cinco fechas con precio completo para valorar el histórico. Las ejecuciones repetidas sustituyen la observación del mismo día. El histórico comparable empieza el 20 de octubre de 2026, al incorporar ventanas desplazadas por festivos: las observaciones anteriores se conservan, pero no se usan para calcular mínimos o bajadas con estos filtros.

## Aprendizaje contextual de precios y momento de reserva

El objetivo no es buscar únicamente bajadas frente al precio de ayer. Se distinguen:

1. **Valoración contextual del precio actual:** se compara con otras fechas de viaje independientes que tienen el mismo patrón de días de ida/vuelta, la misma clasificación de festivos y una antelación de reserva dentro del mismo tramo. Primero se buscan meses de viaje próximos (±1 mes); si hay menos de **6 fines de semana independientes**, se intenta una referencia general y se etiqueta explícitamente **«estacionalidad no calibrada»**. No cuentan como seis muestras seis consultas repetidas del mismo fin de semana. El «precio competitivo» es información descriptiva; no implica comprar automáticamente.
2. **Dirección del mercado:** se comparan las mismas combinaciones de ida y vuelta observadas en los últimos 3 días con las observadas 4–10 días antes. Se necesita una muestra de al menos seis fines de semana distintos. Esto controla parcialmente el calendario de viaje, pero **no identifica qué causa** los cambios ni predice las tarifas.
3. **Aprendizaje de antelación óptima:** únicamente se evalúan trayectorias de viajes cuya salida ya ocurrió, con observaciones en **al menos tres tramos distintos de antelación**. Son necesarios al menos **ocho viajes completos e independientes**, de temporada (±1 mes), patrón de ida/vuelta y tipo festivo similares, así como evidencia suficiente por tramo. La estimación se expresa como diferencia respecto al mínimo **observado**, no respecto al verdadero mínimo de mercado. Sin datos suficientes, el informe declara **«todavía no calibrada»**, en lugar de recomendar arbitrariamente 30/60/90/180 días.
4. **Factores externos para una fase posterior:** los costes del queroseno, la oferta de asientos, la demanda y las vacaciones escolares pueden afectar tarifas. El monitor semanal de IATA (https://www.iata.org/en/publications/economics/fuel-monitor) es un candidato para contextualizar costes, pero su proveedor Platts no ofrece histórico libre en esa página. **Actualmente no se importan datos de queroseno ni se atribuyen subidas a ese factor.** Solo se incorporarán indicadores con datos accesibles, fechas verificables y suficiente histórico para evaluar si mejoran el resultado.
5. **Validación futura:** analizar en modo cronológico sin mirar precios futuros, y medir cuánto más se habría pagado frente al mínimo efectivamente observado cuando el viaje ya haya pasado. No entrenar ni anunciar ventanas óptimas a partir de vuelos de 2027 todavía no realizados.

El módulo `src/market_learning.py` y la consulta histórica `src/store.py:get_market_learning_history` realizan las tres primeras lecturas. Cada informe muestra el estado de aprendizaje y los precios contextuales disponibles, sin sustituir los límites de decisión provisionales ni comprar vuelos automáticamente.

## Ejecución local

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
python -m unittest discover -s tests -v
python -m src.main
```

La ejecución principal realiza búsquedas reales y envía un correo. Necesita `GMAIL_SMTP_USER`, `GMAIL_SMTP_APP_PASSWORD` y `EMAIL_TO`; configurar estos valores como secretos de GitHub Actions. No incluir credenciales en archivos del repositorio.

El flujo diario guarda `data/prices.db` en caché y como artefacto, y conserva páginas de diagnóstico en `debug/`. El flujo de pruebas de las propuestas de cambios usa datos simulados y no envía correos ni consulta precios.

También publica el artefacto `flight-report`: `report.html` contiene el correo exacto y `report.json` las observaciones y estados de las consultas (esquema versión 1), para revisarlos desde el chat. Las tablas separan escapadas y estancias con festivos sin duplicar viajes, mantienen dos opciones por trayecto y se adaptan a pantallas pequeñas. Un resultado con escalas o de otra aerolínea es una consulta válida que no cumple los filtros, no un fallo de disponibilidad. Las consultas realmente no verificadas se detallan al final. Los registros de Python se publican sin buffering para seguir el progreso.

Las consultas fallidas se reintentan en dos pasadas al final del lote (máximo tres intentos por ruta/fecha, con pausas de 2 y 5 segundos entre pasadas). Los resultados válidos que no cumplen los filtros no se reintentan. Los precios lejanos se guardan a partir de la misma búsqueda; no hay segunda consulta paralela para completar resultados fallidos. Solo se muestran como sin verificar los fallos que persistan tras la recuperación. Los reintentos pueden alargar la ejecución y no garantizan que Google Flights responda.

## Límites

La extracción depende del formato de Google Flights. Los precios y equipaje deben confirmarse en la consulta enlazada. No existe aún detección automática de reservas compradas, cálculo de traslados/equipaje, prioridad personalizada de horarios ni supresión del correo diario por ausencia de cambios. `config/routes.yaml` pertenece a la versión anterior; los filtros activos están en `src/scrapers/google_flights_ui.py` y los horizontes en `src/main.py` y `src/learning.py`.

## Puentes NCIA

`src/holidays.py` recoge las fechas oficiales NCIA de La Haya de 2026 y 2027 facilitadas por el usuario. Incluye los días sustitutorios y el cierre navideño; no añade festivos nacionales que NCIA no haya publicado. La búsqueda añade puentes dentro de los 300 días vigilados y muestrea hasta seis opciones por bloque (de cero a cinco días laborables afectados), priorizando la duración. No es una búsqueda exhaustiva de todas las fechas posibles.

El informe destaca noches en España, festivos y días laborables afectados. Esta última cifra cuenta conservadoramente las fechas laborables posteriores a la ida y hasta la vuelta; presupone trabajar antes de la salida de tarde y no da por autorizado el teletrabajo o las vacaciones. Un regreso temprano puede requerir menos permiso del indicado. Los festivos NCIA habilitan todas las horas en su fecha, y las ventanas laborales se desplazan automáticamente a los días adyacentes; se conservan opciones cortas y puentes. Se conservan las estancias largas que incluyan festivos. El calendario posterior a 2027 está pendiente de publicación.

## Presupuesto anual

Se consideran 46 días de teletrabajo desde España y 30 días de vacaciones por año. El reparto orientativo prioriza teletrabajo y separa años naturales; no afirma que el saldo esté disponible. El consumo real y las reservas aún no están registrados. `estimate_allocation` acepta saldos restantes por año para calcular necesidades sin cubrir. Las alternativas de viaje se muestran individualmente y no constituyen un plan anual acumulado ni descuentan días automáticamente.

El usuario confirma los cupos completos para 2027: 46 días de teletrabajo y 30 de vacaciones. Los días adicionales arrastrados desde 2026 están pendientes de cuantificar y no se incluyen. El saldo de 2026 continúa sin verificar.

### Restricciones de teletrabajo y autorizaciones

- **46 TT en total para el año 2027**, compartidos por todos los viajes. No son 46 por viaje; el bot no afirma conocer el saldo restante sin registros de TT aprobados y consumidos.
- **Máximo ordinario: cinco jornadas de TT consecutivas**. Una secuencia de viernes TT y lunes TT no se considera interrumpida solo por el fin de semana; los días festivos intermedios tampoco reinician la secuencia. Superar cinco jornadas consecutivas requiere autorización especial o reorganización efectiva con vacaciones.
- La selección de alternativas y las estancias unidas da prioridad a opciones compatibles con el límite de cinco jornadas. Las que lo exceden se muestran como **no prioritarias** con advertencia explícita; el bot no tramita ni presupone autorizaciones.
- **Previsión realista de 2027:** enero sin viajes (inicio 1 de febrero), **seis semanas de vacaciones sin TT** aún sin fechas, visita familiar a NL aproximadamente cada **cuatro a seis semanas**, y entre **cero y dos fines de semana adicionales sin viajar** como sensibilidad provisional. La última semana de diciembre está cubierta por festivos NCIA y el sábado 25 de diciembre se marca explícitamente como `holiday_break`. No se descuentan días festivos dos veces.
- En 2027 hay **47 fines de semana** desde febrero; uno ya está confirmado como descanso navideño. El escenario mecánico de volar todos los viernes laborables consumía 45 TT; con estos supuestos, la **previsión razonable es aproximadamente 27–34 TT**, todavía sin comprometer vuelos ni asignar fechas desconocidas. La variación contempla posibles solapamientos de vacaciones/visitas con festivos. Es una estimación, **no** TT aprobados ni saldo disponible.
- La selección y las estancias unidas se valoran frente al **extremo prudente de la proyección**, no frente a los 45 TT del antiguo escenario irreal. Las fechas específicas de viajes comprados, visitas de Raquel y vacaciones deben confirmarse al construir el calendario real; entonces se sustituye la hipótesis por fechas y necesidades efectivas. Las combinaciones que violen 46 TT o cinco jornadas TT consecutivas sin autorización siguen marcadas como no prioritarias.
- El impacto real requiere incorporar las reservas, el teletrabajo efectivamente aprobado, días de vacaciones y excepciones. Un permiso parcial por salida temprana se marca como posible necesidad, no como TT seguro.


## Weekly family travel: preparation phase

The objective is to cover each necessary weekend with family in Spain, not select occasional cheap trips. The report records a daily decision for each date alternative and presents a chronological weekend coverage view. It retains the
existing NCIA holidays, 46 TT / 30 leave allowance for 2027, unknown 2026 balance,
and all existing flight filters. No booking is automatic.

Initial **risk rules**, not learned optimum booking windows:

- Review within three days, never after the decision deadline.
- Close the decision 21 days before ordinary weekly travel, 42 before trips containing an
  NCIA holiday. At that point choose an acceptable fare or change the trip; this
  does not imply that any current fare is good.
- Consider buying early only after seven distinct prior days with complete
  comparable coverage, when the current basket costs at least €20 and 8% less
  than its historical median. These thresholds are policy choices.
- Incomplete/failed searches require verification and cannot generate a buy
  signal. Historical savings compare the cheapest eligible **basket**, whose
  flights can change. No probability of future savings is claimed.

`BookingPolicy` in `src/decisions.py` makes these provisional settings explicit.
The full report still presents vacation/TT usage separately so a low fare does
not hide workday costs. Transport and baggage costs are not yet available and
are **not** included in the fare or replaced with invented estimates.

### Evidence collected from activation onward

Additive SQLite tables retain all returned eligible flight observations (both
operational and long-range), query outcomes and decisions with filter/policy
versions. Repeated legs across trip combinations count once per day. Same-day
reruns replace queried scopes. This is a daily snapshot, not an intraday series.
The existing cheapest-price tables remain intact. Remote fare observations are persisted into the existing learning and detailed-flight tables, without a separate scraper run.

Flight identity currently uses airline, route, departure date and normalized
scheduled departure/arrival times: the scraper returns `N/A` for flight numbers.
Schedule changes split these proxy identities. A missing flight in a failed
search is not evidence of being sold out. Legacy data cannot reconstruct all
individual flights; comparable basket history starts 12 October 2026 but the
new coverage-verified decision series starts only on activation.

### Validation before learned recommendations

Run `python -m src.evaluate_decisions data/prices.db` for read-only walk-forward
policy evaluation. Decisions receive only strictly earlier complete observations.
Only trajectories with at least seven days and an observation within seven days
before departure are included. Output reports chosen date, observed later regret
and difference from the last observed fare; it is not an optimum or success rate.
No evaluation is claimed until production data is available and trips mature. Twice/thrice-weekly samples may miss transient promotions and are not full daily coverage.

Next modelling stages require: continuous cohorts from first search through
purchase cutoff; explicit fare/baggage comparability; enough **distinct departed
flights**, segmented by season, direction, carrier and weekday; then rolling
held-out evaluation against fixed 21/42-day and buy-first-seen baselines. Report
coverage and sample size, avoid treating overlapping alternatives as independent,
and enable finer airline/flight predictions only when evidence improves on the
simple baseline. Do not substitute US-wide purchase-window averages for NL–BCN.

This branch prepares the feature. Merging enables recording and the new report
on the existing scheduled run; no additional run or email is needed for testing.


### Weekly coverage and longer stays

The 300-day horizon begins at the later of today and the confirmed
family start date. The first eight family weekends are checked daily already
during the preparation phase; thereafter daily monitoring applies within
eight weeks, 3x weekly within 20 weeks and 2x weekly out to 300 days.
Each Saturday groups Thursday–Sunday, Thursday–Monday and Friday–Monday choices;
missing or expensive weeks remain visible instead of being replaced by cheaper
weeks. All weekends inside the horizon are listed in a dated historical-price radar. Unsampled weekends explicitly say that their initial check is pending.

`config/family_plan.json` records an optional `required_from`/`required_until`
period and a `weekends` mapping of Saturday ISO date to `pending`, `booked`,
`covered`, `skipped`, `unknown`, `vacation`, `visiting_nl` or
`holiday_break`. The last three, plus `skipped`, disable new flight searches
for that **confirmed Saturday only**. `forecast_assumptions` holds undated
holiday weeks, partner-visit cadence and discretionary skips; those values
change forecasts **without** removing any weekend from the fare tracker.
To confirm specific dates, enter the Saturday ISO date and appropriate status
in `weekends` (e.g. `"2027-06-12": "vacation"`). The family routine starts on **1 February 2027**, confirmed by the user; the first
weekend to cover is **6–7 February**. Purchased flights and deliberate exceptions
have not been confirmed. Unknown is never
silently treated as unbooked. Outside-period, purchased, already covered and
skipped weeks receive no new purchase instruction. This is explicit state input,
not automatic Gmail booking reconciliation; no reservation identifiers needed.

For adjacent weekends, query the combined outward/return date alternatives too.
These use existing leg dates and the scraper's per-leg query reuse, with normal
time/airline filters. Compare a continuous stay against the cheapest separate
trip for each weekend. Show fare saving, two avoided legs, additional workdays
and annual TT/leave allocation. Suggestions require approval of presence and
remote-work/leave arrangements. They do not consume balances or presume existing
tickets can be refunded. Overlapping suggestions are alternatives, not additive.

Monthly totals include the full calendar of pending Saturdays in the monitoring horizon
and report only observed prices; unqueried weekends count in the denominator so
a partial month is not presented as a complete budget. Dated vacation, NL family
visits and holiday breaks are excluded; undated forecast skips are not. They are neither spending
records nor full trip cost: purchased trips, extras and ground transfers are
excluded. Weekly detail retains airline/airport/timetable choices. Labour-day
estimates assume work before departure and conservatively count working return
days; early Friday flights may require another day.

The 21/42-day rules remain explicitly provisional **stop-waiting limits**, not a
recommendation to wait until those dates. Validate and replace them using weekly
coverage outcomes; airline/flight-specific learned timing remains future work.


### Señales de campañas en KAIROS

`config/promotions.json` conserva anuncios oficiales verificados, fechas de reserva,
rutas y fechas de viaje conocidas. `src/promotions.py` exporta al calendario una
señal de elegibilidad de ruta, nunca una garantía de descuento del vuelo concreto.
Una bajada requiere al menos 3 días completos de histórico de las mismas fechas
y versión de filtros, y un ahorro de al menos 20 EUR y 15 % frente a la mediana.
La referencia usa los 30 días previos al inicio de las campañas activas; fuera de
campaña usa los 30 días previos al informe. No usa observaciones futuras.
El email añade las fuentes y condiciones generales; los marcadores y el análisis
por fechas están en KAIROS. Se mantienen las búsquedas, decisiones y envío diario.
Los descuentos Prime privados no se estiman ni se aplican a las tarifas públicas.
Los anuncios caducan automáticamente al finalizar su ventana; nuevos anuncios
necesitan fuente y revisión explícita, no se inventan para años posteriores.

### Promotion opportunities (private Site bridge)

Dated campaign terms remain in `config/promotions.json`. They neither accelerate
fare searches nor trigger an alert. An opportunity needs complete, current route
coverage, a booking feed that explicitly covers the trip, and a material
round-trip price reduction (at least €20 and 15%) against at least three days of
verified, identical flight/fare/ancillary baskets within the last 30 days.
At most three actionable opportunities are grouped; alternatives for the same
weekend are combined. A weekend already published can reappear only after a
further material price reduction.

The optional bridge input `confirmed_bookings_meta` is paired with the top-level
`confirmed_bookings` response from the private producer. It requires
`complete: true`, a recent timezone-aware `generated_at`, and inclusive ISO
dates `coverage_from` / `coverage_until`. Nothing infers `unbooked` from
missing, stale, partial, or unversioned data.

The optional live flight input `all_in_quote` contains verified `currency: EUR`,
`total` (including required fees), `fare_id`, `included_extras`, `flight_number`,
`url`, and timezone-aware `observed_at`. The Google Flights base-fare parser
does not supply these data and is not promoted as an all-in quote.

The bridge publishes additive private Site metadata `promotion_opportunities`
and `promotion_notifications`. The latter contains stable IDs and only newly
publishable entries. No separate email or push notification is sent by this
code. A renderer/notification consumer and the two verified inputs must exist
before promising live alerts.
