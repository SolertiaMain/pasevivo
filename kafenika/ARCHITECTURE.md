# Arquitectura de Kafenika

## Contexto y decisión

Pase Vivo opera una distribución CloudFront para su portal y enruta `/brumacafe`, `/brumapilates` y `/muestras` a APIs independientes. El backend de Bruma tiene configuración global de negocio, tablas y credenciales propias. El worktree del demo Kafenika se construyó sobre `483284c` y tiene cambios locales que emiten pases ilustrativos. El repositorio estable cafedemo `107645d` incorpora transacciones, idempotencia, outbox de Wallet, protección de sesiones y gestión de perfiles. Se reutilizó esa base y el diseño del demo en un proyecto independiente. Los repositorios originales conservan sus cambios locales.

Consulta AWS de solo lectura el 22-12-2026 confirmada: `CoffeeRewardsStack`, `PaseVivoWebStack` y `PaseVivoSamplesStack` estaban `UPDATE_COMPLETE`. La Lambda CoffeeRewardsApi utilizaba la imagen con digest `sha256:450b6c52f536becfb0279b91a1a1a59de0465595e991707dc2815d8109644c98` desde 11-12-2026. Se verificaron HTTP 200 en el portal Pase Vivo y la entrada pública Bruma. El tag ECR `32c975e29bca45d3c4ef8b7966cd792f849e3fc0f67c5d0ce06a33a99673510f` coincide con el asset CDK del worktree `bruma-pasevivo/cdk.out/asset.32c975…`. Una comparación recursiva de `app/` y `requirements.txt` entre ese asset y el worktree no mostró diferencias. Por tanto, el código efectivamente desplegado corresponde al worktree basado en `483284c` con sus cambios locales (incluido Kafenika). La copia de Kafenika se construyó con la versión estabilizada posterior, preservando el demo y backend originales.

## Recursos

El 22-12-2026, 17:10 UTC, se completó el despliegue `KafenikaRewardsStack` (`CREATE_COMPLETE`). La función valida el secreto Staff y el material de firma Apple al iniciar en producción. El secreto Apple dedicado es `pasevivo/kafenika/apple-wallet`, con Pass Type ID `pass.com.pasevivo.kafenika.loyalty` y Team ID `LY46NBJ9S4`. La API regional está disponible por su URL temporal HTTPS; los registros públicos y agendas se mantienen deshabilitados hasta habilitar el dominio. La API usa `cloud_watch_role=False` para no reemplazar el rol regional compartido y un LogGroup propio de siete días sin Lambda auxiliar.

```mermaid
flowchart LR
    PV[Pase Vivo CloudFront existente] -->|Redirección /kafenika| DNS[kafenikacoffee.com / Cloudflare DNS]
    U[Cliente y personal] --> DNS
    DNS --> GW[API Gateway Regional REST HTTPS]
    GW --> L[Lambda KafenikaRewardsApi]
    E[EventBridge Scheduler] --> L
    L --> D[(DynamoDB bajo demanda y PITR)]
    L --> S[(S3 privado de pases)]
    L --> SM[Secrets Manager]
    L --> A[Apple Wallet y APNs]
    L --> G[Google Wallet API]
```

- Un stack CDK `KafenikaRewardsStack`; una función de 1024 MB. La cuenta tiene cuota regional de solo 10 ejecuciones Lambda simultáneas según lectura del 22-12-2026; se usa capacidad bajo demanda sin reserva para preservar la cuota compartida. API Gateway limita a cinco solicitudes/s y ráfaga de diez. Sin servicio en ejecución permanente.
- Una API REST regional mantiene el contrato Mangum y binario pkpass de la base. Un dominio regional con certificado ACM para el apex y www evita aprovisionar una segunda distribución CloudFront. Para tráfico pequeño el ahorro de compartir rutas de la API de Bruma sería mínimo frente al acoplamiento y permisos adicionales.
- Cuatro tablas on-demand independientes: clientes y marcadores de unicidad/límite, registros Apple, movimientos/outbox, promociones y entregas. La tabla de clientes utiliza TTL para contadores de abuso. Se conserva la atomicidad e índices existentes y PITR; los índices ByGenerationStatus, ByJobStatus y ByCampaignType permiten a Scheduler consultar estados activos y evitar escaneos completos de historiales. Consolidar esquemas requeriría rehacer transacciones, índices y accesos.
- S3 privado dedicado, cifrado, con versionado y expiración de versiones anteriores tras 30 días. El costo incremental por almacenamiento y solicitudes es pequeño y permite IAM aislado sin introducir permisos en el bucket de otro negocio.
- Dos schedules económicos: cumpleaños a las 08:00 CDMX y promociones/outbox cada minuto. Los jobs se pueden activar por separado de registros públicos (`JOBS_ENABLED`). El retry de Wallet es durable.
- Secreto staff generado por CDK, secreto de Apple dedicado importado, cuenta de servicio Google reutilizada con una clase y prefijo de objeto exclusivos de Kafenika. La autorización efectiva de Google se debe comprobar en el emisor antes de activar.
- CloudWatch con siete días de retención, sin trazas API con datos personales. Presupuesto mensual opcional USD 5 con notificación a 80% y etiqueta de costos Kafenika (activar la etiqueta en Billing).

## Modelo y transacciones

Identificador interno numérico, serial Apple `kafenika-NNN`, objeto Google `kafenika_customer_NNN`, token aleatorio separado para tarjeta privada, QR de escaneo y autenticación web de Apple. El QR no contiene datos personales directos; requiere autenticación staff para consultar el perfil completo o registrar movimientos. El enlace privado de la tarjeta es reutilizable y el personal puede rotarlo sin alterar el QR.

Los marcadores de teléfono son atómicos con el registro, y una operación fallida libera el marcador para reintento. Los movimientos usan un evento idempotente y versión optimista para actualizar cliente, ledger y outbox conjuntamente en DynamoDB. Apple y Google convergen por tareas de reintento; una falla externa no revierte sellos ya acreditados. Las campañas guardan una audiencia y estados de entrega, con leases y revisiones concurrentes; solo una campaña programada y aún no iniciada se puede editar. Se vuelve a verificar la preferencia promocional antes de enviar.

## API

| Método | Ruta | Acceso |
|---|---|---|
| GET | `/`, `/menu`, `/privacidad`, `/health` | Público |
| GET | `/clientes`, `/promociones`, `/dashboard`, `/operaciones` | UI staff, datos protegidos |
| POST | `/api/customers` | Público, consentimiento y límites |
| GET | `/customer/{n}/{token}`, `/customer/{n}/{token}/qr.svg` | Token privado |
| POST | `/wallet/{n}/{token}` | Token privado |
| GET | `/google-wallet/{n}/{token}`, `/scan/{n}/{token}` | Token de acceso/escaneo |
| POST | `/api/scan/{n}/{token}/purchases`, `/redeem` | Staff, ticket detallado o canje, evento idempotente |
| GET/PATCH | `/api/purchases`, `/api/purchases/{id}/history`, `/api/purchases/{id}` | Staff, consulta y corrección de tickets por revisión |
| POST/GET | `/api/staff/login`, `/api/staff/session`, `/api/staff/logout` | Sesión y CSRF |
| GET | `/api/customers`, `/api/customers/{n}/details`, `/staff/customers/{n}/scan` | Staff |
| PATCH | `/api/customers/{n}/profile` | Staff, `If-Match` |
| POST | `/api/customers/{n}/block`, `/reactivate`, `/regenerate-pass-access` | Staff |
| GET/POST | `/api/promotions`, `/api/promotions/preview` | Staff |
| PATCH | `/api/promotions/{id}` | Staff, campaña aún programada |
| GET | `/api/analytics`, `/api/operations` | Staff |
| POST | `/api/operations/jobs/{id}/retry` | Staff |
| GET/POST/DELETE | `/v1/devices/{device}/registrations/{passType}[/{serial}]`, `/v1/passes/{passType}/{serial}`, `/v1/log` | Protocolo Apple Wallet |

Producción configura `PUBLIC_BASE_URL=https://kafenikacoffee.com`. El código verifica el origen en solicitudes con cookies, aplica CSP, HttpOnly y SameSite Strict, evita caché privada y limita cuerpos y encabezados. Las rutas con tokens se excluyen de logs de acceso. Lambda y API Gateway tienen límites y el registro/login usan contadores por IP seudonimizada, 20 intentos por ventana de 15 minutos (TTL de corta duración).
