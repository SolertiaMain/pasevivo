# Resultados de validación · 22-12-2026

## Corrección del dominio (22-12-2026)

El titular confirmó que el dominio registrado es `kafenikacoffee.com`, con doble e. La consulta RDAP mostró registro el 22-12-2026 y DNS delegado a los servidores Cloudflare `jacob.ns.cloudflare.com` y `opal.ns.cloudflare.com`. Se corrigieron los nombres de dominio del backend, CDK y redirección de Pase Vivo. Certificado ACM emitido (`ISSUED`), dos mapeos regionales creados y stack `UPDATE_COMPLETE`. Los cuatro registros fueron configurados por el titular y verificados mediante DNS sobre HTTPS de Cloudflare. El dominio principal responde HTTP 200 con TLS válido y `www` redirige HTTP 308 al canónico. Se detectó caché negativa temporal en algunos resolutores. Véase [Despliegue](../DOMAIN_DEPLOYMENT.md).

## Activación de la identidad Apple y despliegue de backend (17:10 UTC)

- AWS Secrets Manager `pasevivo/kafenika/apple-wallet`, región `us-east-1`, creado y leído de vuelta correctamente. Identidad `pass.com.pasevivo.kafenika.loyalty`, Team ID `LY46NBJ9S4`, organización Kafenika Coffee Rehab.
- Certificado vigente hasta 2028-01-21 16:50:57 UTC. Se verificaron la clave correspondiente, el sujeto, la cadena Apple Root CA / WWDR G4 y huella de la intermedia contra [Apple PKI](https://www.apple.com/certificateauthority/).
- Se generó un pase de prueba de 556,238 bytes usando el secreto recuperado de AWS, se verificaron los diez hashes del manifiesto y la firma CMS con OpenSSL contra Apple Root CA. Pase sintético en memoria, sin alta de clientes.
- Conexión TLS 1.3 establecida con `api.push.apple.com` empleando el certificado y clave; verificación TLS OK. Validación de notificación push a dispositivo físico pendiente.
- CDK diff revisado, se eliminó el recurso regional compartido `AWS::ApiGateway::Account` (el rol de Bruma permanece disponible) y se utilizó un grupo de logs directo con siete días de retención. Stack `KafenikaRewardsStack` desplegado `CREATE_COMPLETE`, Lambda `KafenikaRewardsApi` activa con las variables de identidad definitivas y verificación de credenciales en el arranque.
- API regional de revisión [https://pnvg4e40m8.execute-api.us-east-1.amazonaws.com/prod/](https://pnvg4e40m8.execute-api.us-east-1.amazonaws.com/prod/). HTTP 200 en `/health`, raíz, menú, clientes, promociones, privacidad y gráficos Wallet. HTTP 403 en APIs privadas sin sesión. Login, consulta de clientes, promociones, métricas, operaciones y logout autenticados HTTP 200; cero clientes. Registro público HTTP 503 por configuración deshabilitada. Consulta de un pase Apple inexistente HTTP 404.
- Ambos schedules están `DISABLED`. El dominio canónico y el certificado ACM continúan pendientes; no se crearon objetos Google Wallet ni se enviaron campañas. Bruma y Pase Vivo HTTP 200, digest de imagen de Bruma y rol compartido API Gateway verificados.
- Suite actual: **147 pruebas aprobadas**, escaneo de secretos aprobado. Dos pruebas nuevas cubren rechazo de Pass Type ID y Team ID ajenos en producción.

## Evidencia de la fase inicial de estructura (07:43 CST)

En la fase inicial las pruebas se ejecutaron exclusivamente sobre la implementación local o consultas externas de solo lectura. La fase actual deja lista la estructura. Se pospusieron la creación de recursos AWS, la delegación DNS y los certificados Apple según la indicación del titular.

## Resultados automatizados

| Verificación | Resultado |
|---|---|
| `python -m pytest -q` | 145 pruebas aprobadas. Unitarias, integración, transacciones simuladas DynamoDB (Moto), registro y estado de cliente, teléfonos duplicados, consentimiento, idempotencia, sellos, canjes, cumpleaños, campañas, edición, opt-in, jobs, recuperación, sesión, CSRF, autorización, QR privado, índices, Apple y Google Wallet. |
| Contenedor Lambda | Construcción Docker local exitosa sobre Lambda Python 3.12, incluyendo `qrcode`. |
| Integración API Gateway | Evento REST realista manejado por Mangum dentro del contenedor sin red: HTTP 200 en raíz, menú, clientes, promociones, health e imagen Wallet. HTTP 403 en `/api/customers` sin credenciales. Se corrigió y cubrió una incompatibilidad del middleware con `raw_path=None` de Mangum. |
| CDK | Síntesis correcta de `KafenikaRewardsStack` en configuración inicial deshabilitada y configuración de producción con ARN/Pass Type ID sintéticos. Comprobación de tablas aisladas, agendas, mapeo regional de apex/www y presupuesto opcional. |
| CloudFormation | AWS `validate-template` de la plantilla complementaria Pase Vivo exitosa. Cinco casos locales de redirección verificados con Node, incluidas rutas de demo heredadas y query. |
| Secretos | Escáner de alta confianza del proyecto, aprobado. |
| Análisis estático Bandit | Cero hallazgos de severidad media o alta. |
| pip-audit | Runtime: sin vulnerabilidades conocidas. Infraestructura: sin vulnerabilidades conocidas aplicables, conservando la excepción preexistente `GHSA-464c-974j-9xm6` para CodeBuild (el stack no utiliza CodeBuild). |
| Navegador Playwright Chromium | Registro de cliente sintético, generación QR y tarjeta privada, login personal, búsqueda KC, diez sellos y recompensa, canje, creación y edición de promoción, paneles/privacidad, navegación y layouts 390 px y 1440 px sin desbordamiento horizontal, errores JavaScript ni recursos propios fallidos. |

El conjunto Moto emite advertencias de deprecación de `datetime.utcnow` de botocore; no produjo fallos. El entorno de navegador usa almacenamiento en memoria y proveedores locales simulados. Los certificados sintéticos utilizados en pruebas de firma no son válidos para distribución real.

## Evidencia visual

- [Registro escritorio](screenshots/registro-desktop.png) y [registro móvil](screenshots/registro-mobile.png)
- [Menú escritorio](screenshots/menu-desktop.png) y [menú móvil](screenshots/menu-mobile.png)
- [Tarjeta digital móvil](screenshots/tarjeta-mobile.png)
- [Clientes escritorio](screenshots/clientes-desktop.png) y [clientes móvil](screenshots/clientes-mobile.png)
- [Promociones escritorio](screenshots/promociones-desktop.png) y [promociones móvil](screenshots/promociones-mobile.png)
- [Dashboard de métricas](screenshots/metricas-desktop.png) y [operaciones](screenshots/operaciones-desktop.png)
- [Aviso de privacidad móvil](screenshots/privacidad-mobile.png)

Las tarjetas y campañas de las capturas corresponden a clientes ficticios generados durante las pruebas. El fallo deliberado de acceso administrativo sin credenciales se verifica por API y no forma parte de los flujos de navegador autenticados.

## Comprobaciones externas

- AWS: consulta de recursos y de la cuota regional Lambda, uso de Free Tier y comparación del asset CDK publicado en Bruma. El listado CloudFormation no contiene un stack Kafenika.
- Pase Vivo, Bruma Café y demo Kafenika bajo `/brumacafe/kafenika/`: HTTP 200. Los repositorios fuente y los recursos compartidos no se modificaron.
- Google: lectura del emisor existente 3388000000023156382 HTTP 200; la clase Kafenika `kafenika_coffee_rehab_v1` aún no existe (404). No se crearon clases ni objetos ni se enviaron mensajes.
- El dominio en la fase inicial tenía la grafía `kafenikacoffe.com`, que no estaba registrado. La variante correcta se confirmó posteriormente. Se preparó el despliegue para Cloudflare, ACM regional y redirección en CloudFront de Pase Vivo.
- Apple: sin secreto ni Pass Type ID dedicado disponibles aún. Firma, empaquetado, registro de dispositivos, actualización y notificaciones se ejercitaron con datos sintéticos.

## Validaciones pendientes en la fase de activación

Instalación real en iPhone y Android, notificaciones y actualización remota de tarjetas instaladas, revisión/publicación de Google Wallet, certificado de Apple y APNs reales, certificado ACM y DNS, confirmación del pin exacto de Kafenika, revisión del aviso por responsable del negocio, y prueba de carga/costos con cuenta y tráfico reales. Las pruebas de cámara física y georrelevancia requieren dispositivos autorizados. El procedimiento está en [Despliegue y recuperación](../DOMAIN_DEPLOYMENT.md).
