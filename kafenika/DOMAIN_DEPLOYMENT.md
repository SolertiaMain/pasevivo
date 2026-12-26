# Despliegue y recuperación

Estado: material Apple definitivo validado y guardado en AWS Secrets Manager el 22-12-2026. El titular confirmó que el dominio registrado es `kafenikacoffee.com` (doble e). Está delegado en Cloudflare; certificado ACM emitido el 22-12-2026 y en uso en los dos dominios regionales. El [dominio oficial](https://kafenikacoffee.com/) está habilitado para registros públicos de prueba y la ejecución de tareas programadas. El acceso execute-api directo quedó deshabilitado.

## 1. Identidad y secretos

- Pass Type ID emitido `pass.com.pasevivo.kafenika.loyalty`, Team ID `LY46NBJ9S4`, nombre de organización Kafenika Coffee Rehab. Certificado válido hasta el 21-01-2028 16:50:57 UTC.
- El secreto ya está guardado en Secrets Manager de `us-east-1` como secreto JSON dedicado `pasevivo/kafenika/apple-wallet` con `pass_type_identifier`, `team_identifier`, `organization_name`, `certificate_pem`, `private_key_pem`, `private_key_password` (si aplica) y `wwdr_certificate_pem`. Emplear archivos privados de permisos restrictivos. El script `scripts/create_secret_payload.py` genera el formato; dirigir su salida a archivo temporal protegido, nunca al historial ni al repositorio.
- Ejecutar un preflight de solo lectura con `WALLET_SECRET_ARN=pasevivo/kafenika/apple-wallet` y `APPLE_PASS_TYPE_ID` verificado: `.venv/bin/python -m scripts.wallet_preflight --apple`. Para Google usar `GOOGLE_WALLET_SECRET_ARN`, `GOOGLE_WALLET_ISSUER_ID` y `GOOGLE_WALLET_CLASS_SUFFIX` y ejecutar con `--google`. El segundo devuelve el estado de publicación de la clase existente o indica que todavía debe crearse.
- Verificar que Google Wallet permita aprovisionar la clase `3388000000023156382.kafenika_coffee_rehab_v1` con la cuenta existente; confirmar acceso de publicación real en Google Pay & Wallet Console.
- Revisar aviso de privacidad con datos fiscales/identidad legal del responsable y canal ARCO; confirmar coordenadas y dirección. El texto inicial está en `/privacidad`.

## 2. HTTPS regional sin nueva distribución

El certificado público ACM de `us-east-1` para `kafenikacoffee.com` y `www.kafenikacoffee.com` está `ISSUED`. Los siguientes registros fueron publicados en Cloudflare → DNS → Records, en modo **DNS only** (TTL Auto). Conservarlos para la renovación.

| Tipo | Nombre | Destino |
|---|---|---|
| CNAME | `_2f940df62c625046b35c7d175846ccb3` | `_f817e4f789eedc243627aa7c9ec05e69.wzccmgtwzk.acm-validations.aws` |
| CNAME | `_9b705de4b27b581028ede872067d67c5.www` | `_46ed47471e0346f5c39a0ebdb2806c07.wzccmgtwzk.acm-validations.aws` |

Los siguientes registros de enrutamiento también están publicados en Cloudflare, según verificación con DNS sobre HTTPS de Cloudflare el 22-12-2026.

| Tipo | Nombre | Destino |
|---|---|---|
| CNAME | `@` | `d-7j1bs9sw7k.execute-api.us-east-1.amazonaws.com` |
| CNAME | `www` | `d-2uy8rg9kqg.execute-api.us-east-1.amazonaws.com` |

El apex utiliza CNAME flattening de Cloudflare. Se verificó HTTPS con el certificado válido en el dominio principal y redirección 308 de `www` hacia el dominio canónico. Los resolutores con la respuesta negativa anterior en caché pueden tardar en actualizarse.

La configuración predeterminada de CDK y `.env.example` conserva el dominio y ARN del certificado actuales para despliegues posteriores. Las variables de producción se pasan al proceso CDK, nunca con secretos PEM en el environment. Usar ARN del certificado emitido, Pass Type ID exacto y coordenadas confirmadas. Definir la dirección de correo del responsable AWS de costos en `KAFENIKA_BUDGET_EMAIL` y activar la etiqueta `Project` como etiqueta de asignación de costos en Billing.

```bash
make install
make install-infra
export CDK_DEFAULT_REGION=us-east-1
export CAFE_PUBLIC_BASE_URL=https://kafenikacoffee.com
export APPLE_WALLET_SECRET_NAME=pasevivo/kafenika/apple-wallet
export APPLE_PASS_TYPE_ID=pass.com.pasevivo.kafenika.loyalty
export APPLE_TEAM_ID=LY46NBJ9S4
export KAFENIKA_CERTIFICATE_ARN=arn:aws:acm:us-east-1:345667997438:certificate/e6559f26-66a6-4eae-ae47-f92fea889e4c
# Exportar CAFE_LATITUDE, CAFE_LONGITUDE y KAFENIKA_BUDGET_EMAIL con valores verificados.
export ENROLLMENT_ENABLED=true
export JOBS_ENABLED=true
make test
make synth
make diff
```

Revisar que el diff modifica únicamente `KafenikaRewardsStack` (sin recursos regionales compartidos de API Gateway). Verificar la cuota Lambda regional (10 ejecuciones a la fecha del análisis) y carga de otros clientes; la función utiliza capacidad bajo demanda compartida con API Gateway limitado a 5 solicitudes/s y ráfaga de 10. Si se requiere simultaneidad superior, solicitar incremento de cuota antes de cambiar los límites de producción. Actualizar el stack existente con `make deploy`, tras validar presupuesto y configuración. El CDK devuelve `CanonicalDnsTarget` y `WwwDnsTarget`; crear CNAME apex `@` (Cloudflare CNAME flattening) y `www` hacia dichos destinos. Usar DNS-only inicialmente para acceso HTTPS directo a API Gateway. Comprobar TLS, raíz, www (308 al canónico), `/menu`, `/clientes`, `/promociones`, `/privacidad`, `/health` y recursos HTTPS.

El secreto `kafenika/staff` contiene la contraseña del panel en `staff_login_password` y la clave técnica aleatoria en `staff_api_key`, que se usa para firmar las sesiones y autenticar servicios internos. Entregar al encargado únicamente la contraseña del panel y comprobar el inicio de sesión. Para una rotación, actualizar ambas claves de forma atómica en Secrets Manager y reciclar la Lambda mediante despliegue. Configurar `ENROLLMENT_ENABLED=true` y `JOBS_ENABLED=true` solo después de validar certificados, identidad, aviso y configuración. Repetir diff antes de actualizar el stack. Realizar alta de prueba identificada y validación real en Apple y Google desde dispositivos autorizados.

## 3. Pase Vivo

`infra/pasevivo-site-kafenika.yaml` se preparó a partir de la plantilla CloudFormation efectivamente desplegada de `PaseVivoWebStack` al 22-12-2026. Contiene una función de redirección canónica y cuatro rutas más específicas, antes de las rutas de Bruma. No implica un cambio en el backend de Bruma. La función conserva el sufijo y query de enlaces de Kafenika; los enlaces ilustrativos del demo anterior envían a inscripción.

Volver a obtener la plantilla viva antes de aplicar; si ha cambiado, integrar solo estas adiciones en la versión actual. Crear un change set CloudFormation con los valores anteriores de todos los parámetros. Revisarlo, confirmar que la distribución existente se actualiza sin sustitución y que no cambia ningún recurso de Bruma, Pilates, Muestras ni S3. Ejecutar solo después de que el dominio canónico responda.

Verificar `https://pasevivo.com/kafenika/` y `/kafenika/menu` y `https://pasevivo.com/brumacafe/kafenika/`. Verificar de nuevo las rutas de Pase Vivo y Bruma y que ninguna API privada permite acceso sin autenticación. Durante la validación inicial usar únicamente clientes de prueba y evitar campañas masivas.

## 4. Recuperación

- Deshabilitar altas nuevas con `ENROLLMENT_ENABLED=false` y mantener `JOBS_ENABLED=true` si ya existen clientes; recompensas y reintentos continúan disponibles. Conservar la base pública y la identidad Wallet de los pases ya instalados.
- Guardar antes de cada despliegue la plantilla vigente del stack, digest de imagen y configuración de Lambda. CloudFormation revierte actualizaciones fallidas, y el digest previo permite recuperar Lambda si hace falta.
- Al renovar el certificado Apple, mantener el mismo Pass Type ID, actualizar el secreto dedicado, ejecutar el preflight y realizar una actualización de Lambda que recicle sus entornos para renovar el contenido en caché.
- Las tablas DynamoDB tienen PITR y política Retain; el bucket también es Retain, cifrado y versionado. Restaurar hacia tablas nuevas y validar consistencia antes de cambiar el entorno de Lambda. Los pases se reconstruyen desde el saldo y datos persistentes.
- Para retirar la redirección de Pase Vivo, usar la plantilla anterior y un change set que retire únicamente las nuevas rutas y función.
- Operaciones con Wallet pendientes se visualizan en `/operaciones` y se reintentan por el personal. Evitar repetir manualmente la compra o canje para corregir una notificación, porque el saldo ya pudo quedar confirmado.
