# Wallet de Kafenika

## Apple Wallet

Identidad definitiva de Apple Developer configurada el 22-12-2026: Pass Type ID `pass.com.pasevivo.kafenika.loyalty`, Team ID `LY46NBJ9S4`, organización Kafenika Coffee Rehab. Secreto AWS `pasevivo/kafenika/apple-wallet` en `us-east-1`; certificado vigente hasta el 21-01-2028 16:50:57 UTC. El flujo utiliza un `storeCard` con serial `kafenika-{número}`, token Apple independiente, URL web service canónica y QR que identifica al cliente. La tarjeta visualiza el titular, diez sellos, premios, bebida favorita, cumpleaños, Instagram y dirección. Las imágenes tienen variantes 1x, 2x y 3x. La firma del manifiesto SHA-1 exigido por Apple usa CMS PKCS#7 separado con SHA-256 y el certificado WWDR correspondiente.

El preflight `WalletPassService.validate_signing_material` valida identidad (UID y OU), fechas, correspondencia de llave privada y certificado, y emisor WWDR. Se verificaron la cadena completa con Apple Root CA y WWDR G4 oficiales, la correspondencia criptográfica, la vigencia, la lectura del secreto en AWS, el manifiesto y una firma CMS real usando un pase sintético generado en memoria. El servidor APNs aceptó una conexión TLS 1.3 con el certificado configurado; la entrega de una notificación a un dispositivo físico aún requiere probarse. La emisión de tarjetas para clientes comienza tras activar el dominio canónico.

Cuando personal registra sello, canje, cumpleaños, perfil o promoción, se confirma la transacción y se guarda un job de Wallet. Se firma nuevamente la tarjeta conservando serial, Pass Type ID y token, y se notifica a APNs con el tópico correspondiente. Wallet pide la lista de seriales actualizados y descarga el nuevo pase. Las rutas implementan registro de dispositivo, baja, lista, actualización, autenticación `ApplePass`, ETag y fecha de modificación. Se eliminan tokens APNs que devuelven 410; los fallos recuperables quedan en el outbox.

La instalación inicial se realiza por enlace directo HTTPS a `/wallet/{número}/{token}/kafenika.pkpass`, que devuelve `application/vnd.apple.pkpass` con el pase firmado y los datos actuales. El formulario de las páginas anteriores redirige al mismo dominio. Esta entrega evita el bloqueo observado en el navegador al enviar el formulario hacia S3 bajo la política `form-action 'self'`.

Relevancia geográfica mediante `locations`, `maxDistance` y texto relevante cuando las coordenadas verificadas están disponibles. iOS decide el momento y forma de mostrar la tarjeta. El proveedor no garantiza una notificación de proximidad.

## Google Wallet

Clase de lealtad `3388000000023156382.kafenika_coffee_rehab_v1`, objetos `kafenika_customer_{número}` exclusivos, QR coherente con Apple, logo y sellos servidos por HTTPS. El servicio obtiene OAuth de cuenta de servicio y firma JWT RS256 de instalación, crea/actualiza objetos de lealtad, actualiza el saldo e informa promociones mediante mensajes soportados. El 22-12-2026 se creó la clase de Kafenika y Google devolvió el estado `approved`. También se emitió un objeto `active` para un perfil sintético de demostración, con el logo y las imágenes HTTPS del nuevo diseño. Queda por comprobar la instalación y visualización en un dispositivo Android.

## Diseño de las tarjetas

Las tarjetas de demostración y el programa de lealtad utilizan nueve máscaras de lucha libre de la marca y el perro rojo esquelético oficial en el décimo sello. Apple utiliza una composición de dos filas y Google una cuadrícula de nueve máscaras con el perro a la derecha. Las imágenes cuentan con once estados, de cero a diez sellos, y el perro se ilumina al completar el ciclo. El regalo de cumpleaños se contabiliza independientemente y no completa el ciclo de sellos. Los activos v2 están disponibles por HTTPS y se conserva la versión v1 para enlaces anteriores.

El [onboarding de demostración](https://kafenikacoffee.com/demo/onboarding) requiere una sesión de personal. Los perfiles de prueba quedan identificados y excluidos de campañas promocionales. La primera tarjeta de prueba se emitió en producción y se verificaron la firma CMS de Apple, el manifiesto, los activos gráficos y el alta del objeto Google.

Google Wallet puede utilizar información geográfica de establecimientos admitidos por su API y las preferencias del sistema. Configurar coordenadas verificadas y comprobar la relevancia real en Android. La entrega y visualización de avisos dependen de permisos, cuotas, conectividad y políticas del proveedor.

## Validación antes de producción

- Verificar con Apple un pase real, certificado, manifiesto, firma y web service HTTPS. Instalar en dispositivo físico, emitir diez sellos, canjear, verificar cambios sin reinstalación y reintentos de APNs. Confirmar ubicación.
- Crear clase y objeto de prueba en el emisor autorizado de Google una vez que el sitio pueda servir los activos por HTTPS. Instalar en Android, comprobar saldos, recompensa y QR, validar notificación y límites de mensajes. Usar cuentas de prueba.
- Usar los mismos Pass Type ID y prefijos de serial/objeto en todas las actualizaciones futuras. El cambio de identidad requiere emitir una nueva tarjeta.

Documentación oficial consultada:

- [Apple PKI](https://www.apple.com/certificateauthority/)
- [Certificados intermedios WWDR](https://developer.apple.com/help/account/certificates/wwdr-intermediate-certificates)
- [Apple Wallet Pass](https://developer.apple.com/documentation/WalletPasses/Pass)
- [Apple Wallet Updating passes](https://developer.apple.com/library/archive/documentation/UserExperience/Conceptual/PassKit_PG/Updating.html)
- [Google Wallet Loyalty](https://developers.google.com/wallet/retail/loyalty-cards/use-cases/create)
- [Google Wallet Go live](https://developers.google.com/wallet/retail/loyalty-cards/getting-started/issuer-onboarding)
