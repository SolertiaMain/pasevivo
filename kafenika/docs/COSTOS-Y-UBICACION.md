# Kafenika: costos incrementales y verificación de ubicación

Documento de preproducción. Estimación en USD por mes de 30 días, antes de
impuestos, soporte AWS, descuentos o créditos. La transferencia está estimada por separado. No es
una cotización: los precios dependen de la región, la cuenta y el consumo real.

## Alcance y lo que realmente declara el stack

El cálculo cubre una Lambda única x86 de 1,024 MB, API Gateway REST (la opción
que usa hoy `LambdaRestApi`; se compara también HTTP API), cuatro tablas
DynamoDB en modo on-demand con PITR, S3 Standard, dos schedules de EventBridge
Scheduler, dos secretos nuevos Apple/staff y reutilización de un secreto Google,
y CloudFront ya compartido.

La implementación inspeccionada tiene estos detalles importantes:

- Las cuatro tablas son `KafenikaRewardsCustomers`,
  `KafenikaRewardsWalletRegistrations`, `KafenikaRewardsActivity` y
  `KafenikaRewardsPromotions`, todas con `PAY_PER_REQUEST` y PITR ([stack](../infra/coffee_rewards_stack.py:31)).
- La Lambda es `KafenikaRewardsApi`, x86, 1,024 MB, sin concurrencia reservada. AWS devuelve cuota regional de diez ejecuciones simultáneas, todas compartidas; reservar cinco no es viable. API Gateway tiene límites de tráfico para carga inicial.
- El bucket es privado, cifrado, versionado y expira versiones no actuales a
  los 30 días ([stack](../infra/coffee_rewards_stack.py:86)).
- Las agendas son una invocación diaria (`cron`, 30 al mes) y otra cada minuto
  (43,200 al mes), habilitadas sólo cuando `JOBS_ENABLED=true`
  ([stack](../infra/coffee_rewards_stack.py:169), [stack](../infra/coffee_rewards_stack.py:211)).
- El stack importa el secreto Apple exclusivo `pasevivo/kafenika/apple-wallet`, creado con los certificados definitivos el 22-12-2026, y el secreto Google existente. Crea exclusivamente el secreto staff `kafenika/staff`. Los dos secretos nuevos tienen un costo fijo conjunto USD 0.80/mes al completar la configuración.
- Índices secundarios sobre estado de generación, jobs Wallet y campañas evitan escanear historiales completos cada minuto. Los índices añaden consumo de escritura proporcional a las modificaciones.
- La API regional ofrece su propio nombre de dominio con ACM. La distribución CloudFront existente recibe solamente el tráfico de redirección de los enlaces de Pase Vivo.

## Precios usados y fuentes oficiales

Se toma `us-east-1` como referencia, porque es el valor predeterminado de la
configuración. Hay que recalcular si se despliega en otra región.

| Servicio | Precio de referencia usado | Fuente |
|---|---:|---|
| Lambda x86 | USD 0.0000166667 por GB-s y USD 0.20 por millón de solicitudes; el nivel gratuito incluye 400,000 GB-s y 1 millón de solicitudes | [Lambda Pricing](https://aws.amazon.com/lambda/pricing/) |
| API Gateway REST | USD 3.50 por millón de llamadas en el primer tramo; 1 millón gratis durante los primeros 12 meses de la cuenta | [API Gateway Pricing](https://aws.amazon.com/api-gateway/pricing/) |
| API Gateway HTTP | USD 1.00 por millón en `us-east-1`; el mismo millón gratis durante los primeros 12 meses | [API Gateway Pricing](https://aws.amazon.com/api-gateway/pricing/) |
| DynamoDB on-demand | USD 0.625 por millón de escrituras de 1 KB y USD 0.125 por millón de unidades de lectura de 4 KB | [DynamoDB Pricing](https://aws.amazon.com/dynamodb/pricing/) |
| DynamoDB PITR | USD 0.20 por GB-mes del tamaño de tabla e índices locales | [PITR](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/PointInTimeRecovery_Howitworks.html) |
| S3 Standard | USD 0.023 por GB-mes; PUT USD 0.005/1,000; GET USD 0.0004/1,000 | [S3 Pricing](https://aws.amazon.com/s3/pricing/) |
| EventBridge Scheduler | 14 millones de invocaciones gratis al mes; después, USD 1 por millón | [Scheduler](https://aws.amazon.com/eventbridge/scheduler/), [EventBridge Pricing](https://aws.amazon.com/eventbridge/pricing/) |
| Secrets Manager | USD 0.40 por secreto-mes y USD 0.05 por 10,000 llamadas API | [Secrets Manager Pricing](https://aws.amazon.com/secrets-manager/pricing/) |
| ECR privado | USD 0.10 por GB-mes; transferencia a Lambda en la misma región sin costo | [ECR Pricing](https://aws.amazon.com/ecr/pricing/) |
| CloudWatch | USD 0.50 por GB ingerido, USD 0.03 por GB-mes archivado; 5 GB de cuota gratuita de logs disponible por cuenta | [CloudWatch Pricing](https://aws.amazon.com/cloudwatch/pricing/) |
| ACM y AWS Budgets | Certificado público no exportable integrado y alertas de presupuesto sin acciones: sin costo adicional | [ACM](https://aws.amazon.com/certificate-manager/pricing/), [Budgets](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/) |
| Transferencia a Internet | Primeros 100 GB mensuales agregados de la cuenta gratuitos; referencia USD 0.09/GB después de la cuota | [AWS Global Network](https://aws.amazon.com/about-aws/global-infrastructure/global-network/faqs/) |
| CloudFront compartido | No se suma una distribución nueva. La cuota gratuita publicada incluye 1 TB de salida y 10 millones de solicitudes/mes; S3/API Gateway hacia CloudFront no cobran transferencia al origen | [CloudFront FAQ](https://aws.amazon.com/cloudfront/faqs/), [CloudFront](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/Introduction.html) |

PITR es continuo (hasta 35 días); no es una copia completa adicional por cada
tabla. Los cargos de DynamoDB se basan en el tamaño real de tabla e índices, no
en el número nominal de tablas.

## Supuestos para los escenarios

“Clientes” significa clientes registrados y activos durante el mes, no
usuarios simultáneos. Para no ocultar el costo fijo de las agendas:

- 25 solicitudes API por cliente y mes. Las agendas invocan Lambda directamente
  y no pasan por API Gateway.
- 200 unidades de lectura y 160 de escritura DynamoDB por cliente y mes, incluyendo índices, transacciones y checkpoints; además, seis consultas de índice por minuto con costo mínimo de 0.5 unidades cada una (129,600 unidades por mes sin tráfico). No se modelan campañas masivas ni picos de uso.
- Cada invocación Lambda dura en promedio 300 ms a 1,024 MB, incluyendo las
  43,230 invocaciones mensuales del Scheduler (43,200 por minuto + 30 diarias).
  Es una hipótesis, no una medición; Wallet, cold starts y llamadas externas
  pueden elevarla.
- S3: 3 PUT y 30 GET por cliente/mes; 600 KB promedio retenidos por cliente
  considerando versiones activas y el ciclo de vida de 30 días.
- 20 KB de datos DynamoDB por cliente incluyendo índices; almacenamiento a USD 0.25/GB-mes y PITR USD 0.20/GB-mes.
- Dos secretos nuevos (Apple y staff). Google es compartido y no añade un
  secreto-mes. Se supone que las lecturas de secretos caben en 100 llamadas al
  mes; su cargo es menor a un centavo.
- CloudWatch: 1 KB de logs por invocación Lambda con retención de siete días, estimación conservadora de volumen con errores escasos. Sin trazas ni métricas detalladas de API Gateway.
- ECR: 0.5 GB de imágenes retenidas, incluyendo rollback, USD 0.05/mes. La imagen existente de Bruma tiene tamaño comprimido de 226,711,682 bytes según consulta AWS de solo lectura. Las capas de imagen pueden compartirse en el repositorio CDK existente.
- Transferencia directa desde API regional y S3: 2.5 GB por cada 1,000 clientes durante el mes, con activos de menú, tarjeta y pases. Las redirecciones CloudFront de Pase Vivo son de tamaño mínimo y caben en la cuota publicada de solicitudes.
- Presupuesto USD 5/mes con alerta al 80% por correo, sin acciones de pago. Se requiere activar la etiqueta Project en Billing y definir el destinatario antes del despliegue.

## Estimación mensual

Escenario de operación habilitada (`JOBS_ENABLED=true`), 30 días. Precios en USD, sin aplicar créditos ni cuotas de Lambda/CloudWatch. Scheduler queda dentro de sus 14 millones de invocaciones gratuitas al mes. Se incluye ECR USD 0.05, Secrets Manager USD 0.80 y transferencia por separado.

| Clientes | Invocaciones Lambda | HTTP REST | Lambda | DynamoDB + PITR | S3 | Logs | Total REST | Total HTTP API equivalente | REST si se agota cuota de transferencia |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | 43,230 | $0.00 | $0.23 | $0.02 | $0.00 | $0.02 | **$1.11** | $1.11 | $1.11 |
| 100 | 45,730 | $0.01 | $0.24 | $0.03 | $0.00 | $0.02 | **$1.15** | $1.15 | $1.18 |
| 500 | 55,730 | $0.04 | $0.29 | $0.08 | $0.02 | $0.03 | **$1.32** | $1.28 | $1.43 |
| 1,000 | 68,230 | $0.09 | $0.35 | $0.15 | $0.04 | $0.03 | **$1.52** | $1.46 | $1.74 |

El costo fijo de los dos secretos será USD 0.80 más aproximadamente USD 0.05 por ECR. La segunda agenda genera 43,200 invocaciones aunque no haya clientes. Con cuotas gratuitas disponibles de Lambda y CloudWatch, el total REST sería cerca de USD 0.87–1.13, dependiendo de consumo. La cuenta aloja varios negocios por lo que esas cuotas se comparten; no se presume saldo de Free Tier ni crédito. En modo preproducción con agendas deshabilitadas, los gastos corresponden esencialmente a almacenamiento de imagen y los secretos que existan. El 22-12-2026 se creó el secreto Apple y se completó el aprovisionamiento del stack aislado. Mientras las agendas estén deshabilitadas el costo fijo estimado es de USD 0.85/mes por dos secretos e imagen ECR, más el bajo consumo de validación.

El ahorro teórico de HTTP API frente al contrato REST existente es menor a USD 0.07/mes a 1,000 clientes. Mantener REST reduce el costo de adaptación del manejo de binarios y despliegue. Las cuatro tablas e índices no tienen un costo fijo de capacidad provisionada y no se crea otra distribución o zona Route 53. Consulta real de AWS Free Tier el 22-12-2026: uso de cuenta a la fecha 40,581/1,000,000 solicitudes Lambda, 3,213.97/400,000 GB-s, 30,501/14,000,000 invocaciones programadas y 0.028/5 GB de ingestión CloudWatch. Esto indica margen para los escenarios modelados en el mes observado, sujeto al consumo restante de otros proyectos. No se observó cuota API Gateway en el resultado filtrado, por lo que se mantiene su cargo en los totales. El presupuesto es una alerta, no un límite automático. Tras una semana de tráfico representativo, sustituir los supuestos por consumo efectivo de CloudWatch, DynamoDB, ECR y Cost Explorer y considerar campañas con audiencias grandes. Costos externos de registro de dominio y Apple Developer no incluidos en AWS.

## Dirección, Instagram y DNS público verificado

### Dirección

El repositorio configura como dirección visible:

> C. Amberes 24, Juárez, Cuauhtémoc, 06600 Ciudad de México, CDMX, México.

La [resolución oficial de PAOT/CDMX](https://paot.org.mx/sasd02/ficheros/acuerdos/ac_pub/RECOMENDACION-01-2022.pdf#page=24)
confirma que existe el domicilio Amberes 24, colonia Juárez, Alcaldía
Cuauhtémoc; no confirma que el local sea Kafenika. El edificio 24 aparece en
[OpenStreetMap](https://www.openstreetmap.org/way/1220432545) y el geocodificador
Photon devuelve el centro aproximado **19.4264647, -99.1655357**
([consulta reproducible](https://photon.komoot.io/api/?q=Calle%20Amberes%2024%20Juarez%20Ciudad%20de%20Mexico&limit=5)). Un directorio independiente
publica otra ubicación, **19.42612059, -99.16553191**, para un negocio en el
mismo número ([resultado](https://phon.tel/negocios/macho-vip-dance-bar-en-colonia-juarez/)).

Como hay dos puntos distintos y ninguna fuente del negocio entrega coordenadas
exactas, **no se fija `CAFE_LATITUDE`/`CAFE_LONGITUDE` en producción**. El stack
los deja vacíos por defecto ([stack](../infra/coffee_rewards_stack.py:135),
[configuración](../app/config.py:114)); se debe confirmar el pin con la persona
responsable del local antes de activar georrelevancia.

### Wallet geo

Cuando existen ambas variables, el código añade a Apple Wallet `locations` y
`maxDistance=250` m ([Apple pass](../app/wallet_pass.py:223)) y a Google Wallet
`merchantLocations` ([Google Wallet](../app/google_wallet.py:265)). Apple define
`locations` como lugares de relevancia y `maxDistance` como distancia máxima
([documentación Apple](https://developer.apple.com/documentation/WalletPasses/Pass));
Google advierte que `merchantLocations` usa un radio que determina Google
([referencia Google](https://developers.google.com/wallet/reference/rest/v1/loyaltyobject)).
No debe publicarse el punto geocodificado como exacto ni prometer una alerta:
hay que confirmar el pin y probarlo en dispositivos reales.

### Instagram

El contacto configurado por el stack es
[`https://www.instagram.com/kafenika.mx/`](https://www.instagram.com/kafenika.mx/)
([stack](../infra/coffee_rewards_stack.py:135)). La consulta pública respondió
HTTP 200 el 22 de diciembre de 2026 y el perfil mostró el usuario `kafenika.mx`;
esto verifica que la URL existe, no la titularidad ni que el domicilio sea el
del negocio.

### DNS

Consulta pública realizada el 22 de diciembre de 2026 con `dig`:

| Nombre | Resultado observado |
|---|---|
| `pasevivo.com` | Registros A de CloudFront (`52.222.205.x`) y AAAA de CloudFront |
| `www.pasevivo.com` | CNAME `d3drzsorsb2g5x.cloudfront.net` |
| `kafenikacoffee.com` | Dominio confirmado por el titular, delegado a Cloudflare; sin A/CNAME de tráfico aún |
| `www.kafenikacoffee.com` | Sin A/CNAME resoluble |
| `kafenika.mx` / `www.kafenika.mx` | Sin A/CNAME resoluble |

`https://pasevivo.com/` respondió 200 y `https://pasevivo.com/kafenika/`
respondió 403 en la consulta; no se debe asumir que esa ruta ya publica el
backend. El stack, en cambio, exige como base canónica
`https://kafenikacoffee.com` cuando se habilita el enrolamiento
([validación](../infra/coffee_rewards_stack.py:24)). Antes de desplegar hay que
decidir un único dominio, crear sus registros DNS públicos y certificado ACM,
configurar `CAFE_PUBLIC_BASE_URL` y repetir la comprobación HTTPS. No se afirma
que exista un dominio Kafenika activo mientras esos registros no resuelvan.

## Dependencias antes de producción

1. Completado el 22-12-2026: Pass Type ID, certificado exclusivo y secreto `pasevivo/kafenika/apple-wallet`.
2. Confirmar el pin exacto del local antes de poblar variables geo y emitir pases; la diferencia entre fuentes es aproximadamente 38 m.
3. Configurar los registros en Cloudflare para `kafenikacoffee.com` y `www`, validar ACM solicitado y comprobar HTTPS regional. Aplicar posteriormente la redirección en CloudFront de Pase Vivo.
4. Crear y publicar la clase Kafenika de Google Wallet, probar Wallet en dispositivos reales y medir consumo efectivo. Consulta de solo lectura el 22-12-2026: HTTP 200 de emisor compartido `3388000000023156382`; HTTP 404 para la nueva clase de lealtad de Kafenika. El permiso de lectura permite verificar que las credenciales acceden al emisor, y el estado de publicación se confirma en Google Pay & Wallet Console tras crear la clase.
