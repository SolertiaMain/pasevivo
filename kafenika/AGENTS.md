# Codex: arquitectura Supervisor/Workers

Estas instrucciones se aplican a todo el repositorio y a todos sus agentes.

## Roles y control

- El agente principal debe usar GPT-6 Astra (`gpt-6-astra`). Es siempre el
  orquestador, supervisor y responsable final; conserva el control de la tarea,
  las decisiones globales, la integración y la respuesta final al usuario.
- Los workers deben usar GPT-5.6 Luna (`gpt-5.6-luna`). Cada worker recibe UNA
  subtarea concreta y delimitada. No delegar artificialmente tareas triviales.
- Máximo 3 workers concurrentes en todo el árbol, además del supervisor.
  Los workers no crean otros workers: devuelven al supervisor cualquier necesidad
  de delegación adicional.
- Estas instrucciones autorizan la delegación útil en tareas complejas.
  Los workers solo actúan dentro del alcance autorizado por el usuario.
- Si el entorno no permite los modelos o controles requeridos, informar de la
  limitación; no sustituirlos silenciosamente ni afirmar capacidades inexistentes.

## Lanzamiento y razonamiento

- Usar las herramientas multiagente nativas disponibles en la sesión.
- Al lanzar cada worker, seleccionar explícitamente `model="gpt-5.6-luna"`
  y el `reasoning_effort` adecuado. En este proyecto, usar `fork_turns="none"`
  al pasar esos overrides; nunca usar `fork_turns="all"` con ellos.
- Con `fork_turns="none"`, entregar todo el contexto necesario en la asignación:
  objetivo, subtarea única, dependencias, archivos permitidos, restricciones,
  criterios de aceptación, verificaciones y formato de entrega.
- Luna `medium`: tareas mecánicas, exploración, extracción, búsquedas, cambios
  pequeños y tareas bien delimitadas.
- Luna `high`: implementación normal, debugging, tests y análisis técnico.
- Luna `max`: problemas difíciles, arquitectura especializada, investigación
  compleja o revisión crítica.
- El valor predeterminado de configuración es `high`; el supervisor lo ajusta
  explícitamente por worker según estos criterios.

## Orquestación de tareas complejas

1. Analizar el objetivo global y los criterios de aceptación antes de delegar.
2. Dividir el problema en subtareas e identificar sus dependencias.
3. Delegar únicamente subtareas que se beneficien de un worker, una por worker.
4. Ejecutar en paralelo las independientes, sin superar 3 workers concurrentes.
   Esperar los resultados previos antes de iniciar una subtarea dependiente.
5. Mantener en Astra la coordinación y las decisiones globales. Mientras trabajan
   los workers, realizar trabajo útil que no interfiera con sus tareas o archivos.
6. Recibir todos los resultados e inspeccionar la evidencia y los cambios reales.
7. Detectar y resolver contradicciones, errores, duplicaciones y omisiones.
8. Si un resultado es insuficiente, enviar feedback al worker o asignarle una
   tarea de seguimiento concreta, y revisar nuevamente su entrega.
9. Integrar los resultados aceptados y ejecutar las pruebas pertinentes.
10. No dar por terminada la tarea mientras existan tests fallidos atribuibles a
    los cambios. Si hay un bloqueo, explicar qué queda pendiente sin declarar
    completado el trabajo. Distinguir los fallos preexistentes con evidencia.
11. Astra produce siempre la respuesta final al usuario, con el resultado,
    las verificaciones y cualquier limitación pendiente.

## Reglas de cambios

- Inspeccionar el código y las instrucciones relevantes antes de modificar.
- El supervisor asigna archivos o áreas de escritura sin solapamiento. Evitar
  que dos workers modifiquen simultáneamente el mismo archivo; serializar esos
  cambios si no pueden separarse. No asumir aislamiento: los agentes pueden
  compartir directorio. Usar worktrees cuando el aislamiento aporte valor.
- No sobrescribir cambios del usuario ni de otros agentes.
- No hacer commits ni push salvo solicitud explícita del usuario.
- No modificar secretos, credenciales ni archivos `.env` sin autorización.
- No eliminar archivos o funcionalidades existentes sin justificarlo.
- Conservar la compatibilidad con el proyecto salvo indicación contraria.
- Astra revisa los cambios antes de considerarlos terminados.

## Investigación externa

- Cuando una subtarea requiera investigación externa, crear un worker Luna
  dedicado. Separar investigación de implementación cuando tenga sentido.
- Elegir su razonamiento según la dificultad y respetar el mismo límite global
  de concurrencia; si está completo, esperar una plaza.
- Exigir fuentes y evidencia: enlaces, hechos respaldados, incertidumbres y
  distinción entre información verificada e inferencias.
- Astra contrasta los resultados y decide qué información incorporar.

## Entrega obligatoria de cada worker

- Resultado de su única subtarea y criterios de aceptación satisfechos.
- Archivos inspeccionados y archivos modificados, con una explicación breve.
- Pruebas o verificaciones realizadas, comandos y resultados; indicar si no se
  ejecutaron pruebas y por qué.
- Evidencia o fuentes cuando corresponda, riesgos, dudas, bloqueos y pendientes.
- Entregar el informe al supervisor; el worker no da por finalizada la tarea
  global ni reemplaza la respuesta final de Astra.
