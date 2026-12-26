# Operación de Kafenika

## Personal

1. Abrir `/clientes` y autenticar con la contraseña del panel del negocio (`staff_login_password` en el secreto `kafenika/staff`). Cerrar sesión al terminar en un dispositivo compartido.
2. Buscar por nombre, teléfono o identificador. Capturar el QR desde cámara o abrir terminal individual desde el listado.
3. En la terminal del cliente, seleccionar los productos y tamaños del menú, cantidades y extras. Registrar el descuento si aplica y pulsar **Guardar consumo**. El sistema asigna el folio automáticamente y registra un sello si el total alcanza $150 MXN; los importes menores registran solo una visita. Un código QR nunca constituye autorización de personal por sí mismo.
4. Si hay premio disponible y el cliente solicita canje, pulsar **Canjear bebida gratis**. No duplicar una operación por demora de actualización del Wallet.
5. En el expediente se pueden corregir datos, gestionar la preferencia promocional, bloquear/reactivar y generar un nuevo acceso al pase. Confirmar identidad antes de cambiar datos o recuperar enlaces privados. El acceso anterior queda revocado.
6. En `/operaciones` consultar jobs pendientes/fallidos y usar reintento cuando corresponda. Si el saldo web ya cambió, el reintento debe ser únicamente el de Wallet.

7. Consultar `/consumos` para encontrar un ticket por fecha, cliente o folio. Editar las cantidades, productos, descuento o referencia de factura y anotar el motivo. El nuevo registro conserva el mismo folio y fecha, el sello ya concedido y el historial de importes anteriores. Una anulación excluye el importe y la visita del total de ventas, conservando la auditoría y el sello otorgado.

## Promociones

Desde `/promociones`, introducir mensaje y beneficio, fecha/hora de CDMX, filtros y revisar número de destinatarios. El mensaje puede usar `{nombre}` y `{descuento}`. Se incluyen clientes activos con consentimiento promocional. Envío inmediato o programado; revisar su alcance antes de confirmar. Las campañas futuras que todavía no han iniciado pueden editarse. El historial incluye entregas y reintentos; la confirmación del proveedor no acredita lectura ni garantiza que el sistema del teléfono muestre una notificación.

## Consultas de clientes

El registro genera una tarjeta web privada y QR. Se puede volver a consultar con el enlace privado. Si se pierde el enlace, el equipo genera otro tras verificar identidad. El programa otorga bebida por diez sellos y una bebida anual de cumpleaños. Mantener el registro de operaciones y atender solicitudes de datos personales, rectificación o revocación de promociones en el establecimiento. La identidad real del responsable y canal de privacidad deben confirmarse antes del lanzamiento comercial.

## Operación técnica

`/dashboard` muestra actividad, visitas, recompensas y métricas de campañas. `/operaciones` es la vista de recuperación de Wallet. Para errores recurrentes, revisar CloudWatch de la Lambda y clasificar según el proveedor. La distribución de Pase Vivo y el backend de Bruma tienen administración independiente. No reutilizar la clave staff de Bruma ni su Pass Type ID.
