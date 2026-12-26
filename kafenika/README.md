# Kafenika Coffee Rehab · Pase Vivo

Plataforma de lealtad digital para Kafenika, Ciudad de México. Implementación independiente derivada de la base estabilizada de Bruma (cafedemo `107645d`) y de los recursos gráficos del demo aprobado en el worktree `bruma-pasevivo`.

## Ejecutar localmente

Se requiere Python 3.12. La vista local tiene repositorios en memoria y proveedores Wallet simulados. No usa datos de clientes ni emite mensajes reales. Los datos de prueba desaparecen al reiniciar.

```bash
make install
make install-infra
make local
```

Abrir [http://127.0.0.1:8100/](http://127.0.0.1:8100/). Paneles de prueba `/clientes`, `/promociones`, `/dashboard` y `/operaciones`. La clave del entorno local se toma de `CAFE_STAFF_API_KEY`; el valor de desarrollo de la base es `solertiacafe`. En AWS la contraseña del personal está guardada en Secrets Manager (`staff_login_password`) y la clave técnica de firma de sesiones se conserva aleatoria (`staff_api_key`).

```bash
make test
make synth
```

Para pruebas de navegador reproducibles, iniciar `make local` en una terminal y en otra ejecutar `npm ci`, `npx playwright install chromium` y `npm run test:browser`. Se crean registros y campañas exclusivamente en el almacenamiento local en memoria, y se guardan capturas en `docs/screenshots`.

La descarga de Apple en la vista local es una respuesta ilustrativa. El código de producción genera y firma el paquete real con la identidad dedicada. Google Wallet requiere el emisor y sus credenciales.

## Reglas comerciales confirmadas

- Un sello por ticket de consumo de $150 MXN o más. Los tickets por debajo del mínimo registran una visita. Diez sellos generan una bebida gratis y se inicia un nuevo ciclo.
- Cada ticket tiene un folio consecutivo automático y contiene los productos, cantidades, importes y descuentos. Las correcciones quedan versionadas con su motivo, conservan el folio y preservan los sellos ya otorgados. El panel `/consumos` permite revisar los tickets asociados al programa de lealtad.
- Regalo anual de cumpleaños. Para cumpleaños el 29 de febrero, el sistema otorga el beneficio el 28 de febrero en años no bisiestos.
- Los canjes consumen premios disponibles y las operaciones se registran de manera idempotente.
- Las promociones de Wallet requieren la autorización opcional del cliente.
- La zona horaria del negocio es `America/Mexico_City`.

## Demostración de onboarding

Iniciar sesión como personal en [el registro de demostración](https://kafenikacoffee.com/demo/onboarding), crear un perfil de prueba y añadir la tarjeta a Apple Wallet o Google Wallet. También se puede acceder desde `/clientes`. Las tarjetas muestran nueve máscaras de la marca y el perro rojo en el décimo sello. Los perfiles de demostración se identifican en el panel y quedan excluidos de las promociones.

[Vista previa de ambas tarjetas](docs/screenshots/kafenika-wallet-preview-v2.png).

## Documentación

- [Arquitectura y API](ARCHITECTURE.md)
- [Despliegue, DNS y recuperación](DOMAIN_DEPLOYMENT.md)
- [Apple Wallet y Google Wallet](APPLE_WALLET_PLAN.md)
- [Operación de cafetería](docs/OPERACION.md)
- [Costos y ubicación](docs/COSTOS-Y-UBICACION.md)
- [Resultados de pruebas](docs/VALIDACION.md)

El Pass Type ID definitivo y el certificado Apple se validaron y cargaron en Secrets Manager el 22 de diciembre de 2026. El stack `KafenikaRewardsStack` está desplegado en AWS. El [registro público HTTPS](https://kafenikacoffee.com/) está habilitado para la etapa de pruebas, con emisión de tarjetas Apple y Google Wallet. Los registros de esta etapa se conservarán hasta que se autorice el reinicio previo al lanzamiento comercial.
