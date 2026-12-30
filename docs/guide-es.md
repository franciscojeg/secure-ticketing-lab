# AWS Secure Ticketing Lab
## Guía práctica de Francisco Escobar | versión v0.2.1
**Fecha:** 30 de diciembre de 2026. **Entorno:** Windows con PowerShell, región us-east-1.
**Tiempo estimado:** 7 a 11 horas, incluyendo capturas y documentación.
**Estado:** 24 pruebas locales ejecutadas correctamente, también con un perfil de aws login activo (lógica, handler real con tabla simulada, decisiones del script de operador y transporte MCP). Plantillas validadas con cfn-lint. El despliegue en AWS y las pruebas en la nube están pendientes de ejecución por el autor.

## 0. Propósito y límites
SecureTickets es un sistema ficticio que vende ocho entradas de prueba de USD 35 cada una, sin dinero real. No hay código contra Ticketmundo ni contra ningún sitio externo: todo se ejecuta en tu propia cuenta AWS.

### Caso de origen
Según un [post público de Vicente Zavarce](https://x.com/metavarce/status/2137887550836551976) (Ticketmundo), 29 personas usaron IA para llamar directamente a sus APIs, se saltaron la asignación de asientos y compraron 72 entradas que luego fueron anuladas y reembolsadas. Este laboratorio no reproduce ni describe la arquitectura de Ticketmundo. Solo toma la pregunta que deja el caso: ¿qué pasa cuando un cliente autenticado llama directo a los endpoints de negocio, sin pasar por la fila ni por la reserva?

La respuesta del lab es la evidencia central: **una llamada directa a /purchase sin fila ni reserva devuelve 409 y no escribe nada**. Lo mismo ocurre con una reserva sin admisión. El resto del laboratorio (concurrencia, WAF, CloudFront, MCP) se construye alrededor de esa prueba.

El MCP local es de solo lectura. El operador admite usuarios mediante IAM y DynamoDB: es una aproximación didáctica, no una cola FIFO distribuida apta para producción.

### Qué vas a aprender
- La autenticación JWT no reemplaza la autorización de cada paso del flujo de negocio (OWASP API6:2023).
- Los controles de estado, propiedad y precio deben vivir en el backend.
- Las transacciones de DynamoDB evitan que dos compradores reserven el mismo asiento.
- Un 409 debe significar "regla de negocio" y no esconder un error de programación.
- CloudFront y WAF filtran volumen en el borde, pero no saben si un comprador pasó por la fila.
- Un servidor MCP puede dar a un agente herramientas acotadas sin privilegios especiales.

### Arquitectura
![Arquitectura de SecureTickets v0.2](img/arquitectura-securetickets-v0.2.png)

El diagrama muestra la versión completa. En las fases 1 a 6 el cliente llama directo a API Gateway. La fase 7 agrega CloudFront con WAF de alcance CLOUDFRONT delante de la API. La línea roja es el atajo que el lab cierra: llamar al endpoint regional sin pasar por CloudFront. Cognito actúa como autorizador de API Gateway, no como un salto después de la función. Todos los usuarios de prueba los crea el operador: no hay registro público.

### Modelo de datos
| Clave pk | Campos | Propósito |
|---|---|---|
| Q#sub | state, created, expires, seat | Una entrada en fila por identidad |
| S#A01 a S#A08 | state, owner, hold_until | Ocupación del asiento |
| O#sub | order_id, seat, price_cents, currency, payment | Una compra simulada e idempotente por identidad |

| Estado de la fila | Cómo se llega | Qué permite |
|---|---|---|
| PENDING | POST /queue | Nada: esperar admisión |
| ADMITTED | El operador lo admite con IAM | POST /reserve |
| RESERVED | POST /reserve exitoso | POST /purchase del mismo asiento |
| CONSUMED | POST /purchase exitoso | Repetir la compra devuelve la misma orden |
| EXPIRED | Pasan 20 minutos desde el ingreso | Nada: usar otra identidad |

El asiento tiene estados AVAILABLE (implícito), HELD y SOLD. La reserva dura como máximo 120 segundos. Un HELD vencido se considera disponible y puede reasignarse por escritura condicional. No se usa TTL para seguridad: la fecha se compara explícitamente.

## 1. Preparación y control de costos (30 a 45 min)
Usa preferiblemente una cuenta de laboratorio separada, sin datos reales. No uses root. Necesitas AWS CLI v2, SAM CLI, Python 3.12 y permisos para CloudFormation, IAM (creación de roles y PassRole), S3 de artefactos SAM, Lambda, API Gateway, Cognito, DynamoDB, CloudWatch, WAF y CloudFront (estos dos últimos solo para las fases opcionales).

Instala desde:
- Python: https://www.python.org/downloads/
- AWS CLI: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html
- SAM CLI: https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html
- Git: https://git-scm.com/downloads (opcional)

En Billing > Budgets crea un presupuesto de USD 5 con aviso por correo. No es un límite duro ni detiene servicios.

### Costos verificados (29 dic 2026)
| Servicio | Precio publicado | Para este lab |
|---|---|---|
| AWS WAF hasta el 31 ene 2027 | USD 5 al mes por web ACL, USD 1 al mes por regla (prorrateados por hora), USD 0,60 por millón de solicitudes | Una ACL con dos reglas son USD 7 al mes, unos USD 0,058 por 6 horas |
| AWS WAF desde el 1 feb 2027 | USD 0,01 por hora por recurso asociado a una web ACL (unos USD 7,30 al mes), USD 0,60 por millón de solicitudes inspeccionadas | USD 0,06 por 6 horas por cada recurso protegido (stage de API Gateway o distribución de CloudFront) |
| Amazon CloudFront (pago por uso) | Capa gratuita mensual de 1 TB de transferencia y 10 millones de solicitudes HTTP/HTTPS | Decenas de solicitudes: dentro de la capa gratuita (revisa que siga vigente en tu cuenta) |
| API Gateway, Lambda, DynamoDB, Cognito, CloudWatch, S3 | Pago por uso | Centavos para decenas de solicitudes, sin garantía |

Si ejecutas las dos fases de WAF a la vez tendrás dos web ACL (o dos recursos protegidos desde febrero). El blog de AWS indica además que, con el nuevo modelo, CloudFront no cobra las solicitudes que WAF bloquea. Bot Control y las protecciones avanzadas quedan fuera del lab. CloudFront también ofrece planes de tarifa plana, incluido un plan Free; este lab usa el modelo de pago por uso y no los necesita.

Estos importes no son una cotización. El objetivo es quedar por debajo de unos pocos dólares si eliminas todo el mismo día. No uses NAT Gateway, EC2 ni ALB: no son necesarios.

Precios: https://aws.amazon.com/waf/pricing/ | https://aws.amazon.com/blogs/security/introducing-aws-waf-simplified-pricing/ | https://aws.amazon.com/cloudfront/pricing/ | https://calculator.aws/

### 1.1 Preparar PowerShell
Clona el repositorio (o descomprime el ZIP) y abre PowerShell en la carpeta que contiene template.yaml.

```powershell
aws --version
sam --version
py -3.12 --version
$env:AWS_DEFAULT_REGION = "us-east-1"
$env:LAB_STACK = "secure-tickets-lab"
$env:LAB_EDGE_STACK = "secure-tickets-edge"
aws sts get-caller-identity
```

Estas variables (y `$py`, `$api` y las demás que definas) existen solo en esa ventana de PowerShell. Si abres otra, vuelve a definirlas antes de seguir.

Si ya tienes un perfil AWS, selecciónalo con `$env:AWS_PROFILE = "nombre-de-tu-perfil"`. Si usas IAM Identity Center y aún no creaste un perfil:

```powershell
aws configure sso --profile secure-lab
aws sso login --profile secure-lab
$env:AWS_PROFILE = "secure-lab"
aws sts get-caller-identity
```

### Credenciales temporales con aws login (recomendado)
Con AWS CLI 2.32.0 o superior puedes entrar con tus credenciales de consola y obtener credenciales temporales, sin crear Access Keys:

```powershell
aws login --profile secure-lab
$env:AWS_PROFILE = "secure-lab"
aws sts get-caller-identity
```

La CLI renueva las credenciales cada 15 minutos y la sesión dura como máximo 12 horas (según la duración configurada para el principal). Después vuelve a ejecutar `aws login --profile secure-lab`. Un usuario IAM necesita la política administrada SignInLocalDevelopmentAccess.

Boto3 necesita el paquete `botocore[crt]` para leer estas credenciales. Ya está incluido en scripts/requirements.txt. Sin él, cualquier script que cree un cliente de AWS falla con MissingDependencyException.

AWS SAM CLI trae su propia instalación de Python. SAM CLI 1.176 instalado con winget en Windows leyó la sesión de aws login sin pasos extra (comprobado el 30 dic 2026). Si tu versión de `sam deploy` no la reconoce, usa el puente que AWS documenta para herramientas sin soporte: agrega este perfil en `%USERPROFILE%\.aws\config`

```
[profile secure-lab-process]
credential_process = aws configure export-credentials --profile secure-lab --format process
region = us-east-1
```

y ejecuta SAM con `--profile secure-lab-process`. La CLI entrega y renueva las credenciales.

No publiques la salida de STS sin ocultar el ID de cuenta y el ARN. No pegues Access Keys, contraseñas ni JWT en Kiro, Claude ni otros servicios.

Configura el entorno Python (sin activar scripts):

```powershell
py -3.12 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r scripts/requirements.txt
& $py -m unittest discover -s tests -v
```

Esperado: 24 pruebas OK. Las pruebas del handler usan credenciales falsas dentro de su propio proceso, así que no dependen de tu perfil ni de tu sesión. Incluyen las reglas puras, el handler real de Lambda con una tabla en memoria, las decisiones del script de operador sobre concurrencia y admisión, más una prueba de transporte MCP contra un HTTP simulado en 127.0.0.1. Ninguna llama a AWS. El SDK MCP está acotado a 1.x; no actualices a 2.x sin migrar.

## 2. Prueba offline: el handler real rechaza el atajo (15 a 25 min)
En v0.1 esta fase era una función booleana. En v0.2 se prueba el handler real de Lambda con una tabla simulada en memoria:

```powershell
& $py -m unittest tests.test_app -v
```

Fíjate en estas pruebas:
- `test_direct_purchase_is_rejected_and_writes_nothing`: POST /purchase sin fila ni reserva responde 409 NO_VALID_RESERVATION y no hay ninguna escritura.
- `test_direct_reserve_without_admission`: POST /reserve sin fila o con la fila en PENDING responde 409 QUEUE_NOT_ADMITTED.
- `test_client_cannot_choose_price_or_state`: un cuerpo con price_cents o payment responde 400 INVALID_BODY.
- `test_expression_bug_surfaces_as_500`: si DynamoDB cancela la transacción por un ValidationError, la API responde 500 y no un 409 que parezca un rechazo correcto.

Captura 01: resultado de unittest.
Referencia: OWASP API6:2023, https://api-security.owasp.org/editions/2023/en/0xa6-unrestricted-access-to-sensitive-business-flows/

## 3. Desplegar la API segura (45 a 60 min)
Abre template.yaml e identifica:
- TicketApi: REST API REGIONAL, stage lab, Cognito como autorizador predeterminado.
- TicketFunction: Lambda Python 3.12 con permisos DynamoDB acotados a la tabla.
- TicketTable: DynamoDB on-demand con una clave de partición.
- UserPool y UserPoolClient: usuarios de prueba sin secreto de cliente, USER_PASSWORD_AUTH.
- FunctionLogs: retención de siete días.
- OriginVerifySecret: parámetro opcional de la fase 7. Por ahora queda vacío.

```powershell
sam validate --lint
sam build
sam deploy --stack-name secure-tickets-lab --region us-east-1 --resolve-s3 --capabilities CAPABILITY_IAM --confirm-changeset --save-params
```

No uses `sam deploy --guided` en este paso. El parámetro OriginVerifySecret es NoEcho. En modo guiado SAM vuelve a pedirlo una y otra vez si lo dejas vacío. El comando de arriba toma su valor por defecto (vacío), crea el bucket de artefactos de SAM (`--resolve-s3`), acepta la creación del rol de la función (`--capabilities CAPABILITY_IAM`), te muestra el change set antes de aplicarlo (`--confirm-changeset`) y guarda estos argumentos en samconfig.toml (`--save-params`). Si ya entraste al modo guiado y el prompt se repite, sal con Ctrl+C y usa este comando.

Si SAM pregunta por una función sin autorización, detente y revisa el template: todas las rutas deben tener Cognito. Revisa el change set antes de confirmar.

```powershell
aws cloudformation describe-stacks --stack-name $env:LAB_STACK --query "Stacks[0].Outputs" --output table
$api = aws cloudformation describe-stacks --stack-name $env:LAB_STACK --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue | [0]" --output text
$apiId = aws cloudformation describe-stacks --stack-name $env:LAB_STACK --query "Stacks[0].Outputs[?OutputKey=='ApiId'].OutputValue | [0]" --output text
$apiDomain = aws cloudformation describe-stacks --stack-name $env:LAB_STACK --query "Stacks[0].Outputs[?OutputKey=='ApiDomain'].OutputValue | [0]" --output text
```

En la consola verifica CloudFormation > stack > Resources, API Gateway > Stages > lab, Cognito > User pools, DynamoDB > Tables y Lambda > Functions.
Capturas 02 (stack), 03 (rutas con Cognito) y 04 (tabla vacía). Oculta cuenta, IDs y URL.

## 4. Evidencia central: llamadas directas a la API (30 a 45 min)
Esta es la prueba que cuenta la historia. Un usuario autenticado intenta saltarse el flujo llamando directo a los endpoints de negocio:

```powershell
& $py scripts/lab.py direct-calls --evidence evidence/direct-calls.json
```

El script crea un usuario temporal con contraseña aleatoria que no se imprime y ejecuta siete casos sobre un asiento disponible:

| Caso | Intento | Esperado |
|---|---|---|
| E1 | POST /purchase sin haber entrado a la fila | 409 NO_VALID_RESERVATION |
| E2 | POST /reserve sin haber entrado a la fila | 409 QUEUE_NOT_ADMITTED |
| E3 | POST /purchase con price_cents y payment elegidos por el cliente | 400 INVALID_BODY |
| E4 | POST /queue (la fila queda en PENDING) | 200 |
| E5 | POST /purchase con la fila en PENDING | 409 NO_VALID_RESERVATION |
| E6 | POST /reserve con la fila en PENDING | 409 QUEUE_NOT_ADMITTED |
| E7 | GET /seats después de los atajos | El asiento sigue AVAILABLE |

Al final imprime una tabla Markdown con esperado, obtenido y PASS o FAIL. El archivo evidence/direct-calls.json guarda solo códigos y decisiones: ni tokens ni usuarios ni URL. La carpeta evidence/ está en .gitignore.

Por qué importa: el JWT es válido en todos los casos. API Gateway y Cognito dejan pasar la solicitud porque el usuario existe. Lo que la rechaza es la Lambda, que lee el estado de la fila y del asiento en DynamoDB antes de aceptar cualquier paso. Ese es el control que OWASP API6 pide para flujos de negocio sensibles.

Captura 05: salida completa de direct-calls con la tabla final.

## 5. Flujo completo y concurrencia (45 a 60 min)
Ejecuta la demostración en una pila nueva, sin otros usuarios en la fila:

```powershell
& $py scripts/lab.py demo
```

Crea dos usuarios temporales, repite los atajos del punto 4 con el primero, admite a ambos y emite exactamente dos reservas simultáneas sobre el mismo asiento. No es una prueba de carga.

| Prueba | Resultado esperado |
|---|---|
| Consulta sin JWT | 401 (API Gateway) |
| Atajos E1 a E7 | Igual que en el punto 4 |
| Admisión del operador | ADMITTED al consultar |
| Dos reservas de un asiento | una 200 y una 409 (STATE_CONFLICT o TRANSACTION_CONFLICT) |
| Compra del perdedor | 409 |
| Compra del ganador | 200, payment SIMULATED |
| Repetición de compra | 200, mismo order_id |
| Inventario final | asiento SOLD, una orden |

### Sobre la prueba de concurrencia
DynamoDB puede cancelar las dos transacciones a la vez con el motivo TransactionConflict. Es un resultado seguro (nadie retiene el asiento) pero no muestra un ganador. En v0.2 el script lo trata así:
1. Si hay una 200 y una 409, la prueba es concluyente.
2. Si ambas son 409 por conflicto, imprime INCONCLUSIVE y reintenta una sola vez con otro asiento.
3. Si el reintento también es inconcluso, hace dos reservas secuenciales y el PASS final dice "Concurrency: INCONCLUSIVE". No publiques ese resultado como prueba de concurrencia: vuelve a ejecutar demo en una pila nueva.
4. Dos 200 sobre el mismo asiento es la única falla real y detiene el script.

El 409 ahora distingue dos causas: STATE_CONFLICT (una condición de negocio no se cumplió) y TRANSACTION_CONFLICT (otra transacción tocaba el mismo ítem; el cliente puede reintentar).

Captura 06: salida de demo con PASS. Captura 07: asiento SOLD y una sola orden en DynamoDB > Explore items. No muestres owner ni sub.

### Logs y motivos de cancelación
En v0.1 cualquier transacción cancelada volvía como 409, incluso un error de expresión. En v0.2 la Lambda registra los motivos de cancelación (solo los códigos, nunca valores de ítems ni identidades):

```powershell
$fn = aws cloudformation describe-stacks --stack-name $env:LAB_STACK --query "Stacks[0].Outputs[?OutputKey=='FunctionName'].OutputValue | [0]" --output text
aws logs tail "/aws/lambda/$fn" --since 15m
```

En CloudWatch > Logs Insights sobre /aws/lambda/…:
```
fields @timestamp, @message
| filter @message like /transaction_cancelled|QUEUE_NOT_ADMITTED|NO_VALID_RESERVATION|STATE_CONFLICT|TRANSACTION_CONFLICT/
| sort @timestamp desc
| limit 30
```

Un registro `"decision": "UNEXPECTED"` indica un bug o un problema operativo (por ejemplo ValidationError o ThrottlingError) y viene acompañado de un 500. Captura 08: decisiones de rechazo y motivos de cancelación. El 401 de Cognito no llega a la función: revísalo en las métricas 4XXError de API Gateway.

## 6. AWS WAF regional (45 min, opcional con costo)
Se usa una segunda pila asociada al stage lab:
```powershell
aws cloudformation validate-template --template-body file://waf.yaml
aws cloudformation deploy --template-file waf.yaml --stack-name secure-tickets-waf --parameter-overrides ApiId=$apiId
aws cloudformation describe-stacks --stack-name secure-tickets-waf --query "Stacks[0].Outputs" --output table
```

La ACL incluye:
1. LabProof: bloquea una cabecera de prueba exacta para demostrar la asociación sin generar tráfico.
2. RateLimit: 100 solicitudes por IP en 60 segundos. WAF estima y su bloqueo no es exacto. No identifica personas: varias pueden compartir IP.

```powershell
& $py scripts/lab.py create-user --username mcp-lab
& $py scripts/lab.py waf-check --username mcp-lab
```

Esperado: solicitud normal 200, solicitud marcada 403, PASS. Si ambas dan 200, espera la propagación. Capturas 09 (reglas y asociación) y 10 (200/403).

Si después agregas CloudFront (fase 7), el WAF regional verá como origen las IP de CloudFront, no la del comprador. El límite por IP útil pasa a ser el del borde. Si quieres mantener ambos, revisa la configuración de IP reenviada de AWS WAF (no se probó en este lab). Para ahorrar, puedes saltarte esta fase y hacer solo la 7.

## 7. CloudFront con WAF en el borde (60 a 90 min, opcional, recomendada para Networking & Content Delivery)
CloudFront queda delante de API Gateway, sin caché, con una web ACL de alcance CLOUDFRONT. AWS exige crear esas web ACL en us-east-1; edge.yaml lo valida con una regla de CloudFormation.

### Qué protege cada capa
| Capa | Qué puede decidir | Qué no sabe |
|---|---|---|
| WAF en CloudFront | Volumen por IP, cabeceras, patrones de solicitud, en el borde y antes de llegar a la región | Si el comprador pasó por la fila o tiene una reserva |
| CloudFront | HTTPS, terminación TLS en el borde, métodos permitidos, cabecera secreta hacia el origen | Nada del estado del negocio: la caché está desactivada |
| API Gateway con Cognito | Que el JWT sea válido y la cuota del stage | Qué paso del flujo corresponde |
| Lambda con DynamoDB | Fila, admisión, reserva, dueño, precio, idempotencia | Nada de red: confía en el estado que lee |

Por eso la evidencia del punto 4 se repite a través de CloudFront: el borde deja pasar la compra directa (es una solicitud legítima en forma) y la Lambda la rechaza igual.

### 7.1 Configuración de CloudFront en edge.yaml
- Origen: el dominio regional de API Gateway con OriginPath /lab, solo HTTPS y TLSv1.2.
- Política de caché administrada CachingDisabled: la API es dinámica y por usuario.
- Política de solicitud al origen administrada AllViewerExceptHostHeader: AWS la recomienda para orígenes de API Gateway porque no reenvía el Host del visitante. Con la caché desactivada, esta política reenvía la cabecera Authorization, según el artículo de AWS re:Post citado en las fuentes.
- Cabecera personalizada x-origin-verify con un valor secreto. AWS documenta este patrón para evitar que los usuarios salten CloudFront y lleguen directo al origen.
- PriceClass_100 y HTTP/2 y HTTP/3.

### 7.2 Generar el secreto y desplegar el borde
```powershell
$originSecret = & $py -c "import secrets; print(secrets.token_urlsafe(48))"
aws cloudformation validate-template --template-body file://edge.yaml
aws cloudformation deploy --template-file edge.yaml --stack-name $env:LAB_EDGE_STACK --region us-east-1 --parameter-overrides ApiDomain=$apiDomain OriginVerifySecret=$originSecret
aws cloudformation describe-stacks --stack-name $env:LAB_EDGE_STACK --query "Stacks[0].Outputs" --output table
$edge = aws cloudformation describe-stacks --stack-name $env:LAB_EDGE_STACK --query "Stacks[0].Outputs[?OutputKey=='EdgeUrl'].OutputValue | [0]" --output text
```

La distribución puede tardar varios minutos en quedar desplegada. No imprimas $originSecret ni lo incluyas en capturas.

### 7.3 Cerrar el acceso directo al endpoint regional
El endpoint de API Gateway sigue siendo público. Para que solo CloudFront llegue a la lógica de negocio, despliega otra vez la API con el mismo secreto:

```powershell
sam deploy --parameter-overrides "OriginVerifySecret=$originSecret"
```

El change set esperado muestra dos Modify sin reemplazo: TicketFunction (cambia su variable de entorno) y TicketApi, que CloudFormation marca porque su definición usa el ARN de la función. SAM muestra el parámetro como "*****". Si aparece un Add, un Remove o un reemplazo, no confirmes.

Desde ahora la Lambda responde 403 ORIGIN_NOT_ALLOWED a cualquier solicitud sin la cabecera correcta. Los comandos del lab deben usar `--via edge`.

### 7.4 Probar el borde
```powershell
& $py scripts/lab.py edge-check --username mcp-lab
& $py scripts/lab.py direct-calls --via edge --evidence evidence/direct-calls-edge.json
```

| Prueba de edge-check | Esperado |
|---|---|
| Solicitud normal por CloudFront | 200 |
| Cabecera de prueba por CloudFront | 403 (WAF de borde) |
| Compra sin reserva por CloudFront | 409 NO_VALID_RESERVATION |
| Llamada directa al endpoint regional con JWT válido | 403 ORIGIN_NOT_ALLOWED |

Si la llamada directa da 200, el paso 7.3 no se aplicó. Si todo por CloudFront da 403 de API Gateway, revisa que la política de solicitud al origen sea AllViewerExceptHostHeader. Capturas 11 (distribución y web ACL), 12 (salida de edge-check) y 13 (direct-calls por el borde).

### 7.5 Límites de esta protección
- El secreto queda visible para quien pueda leer la configuración de la distribución o de la Lambda. NoEcho solo lo oculta en CloudFormation. En producción usa Secrets Manager con rotación.
- Una llamada directa sin JWT recibe 401 de API Gateway antes de llegar a la Lambda. Con JWT llega a la Lambda y recibe 403. En ambos casos no toca DynamoDB, pero sí invoca servicios. Una regla de WAF regional que exija la cabecera la detendría antes del autorizador, con el costo de una segunda web ACL.
- El límite de tasa por IP no distingue personas ni agentes. No es una defensa contra bots distribuidos.

## 8. Integración MCP (45 a 60 min)
El MCP se ejecuta localmente por stdio con el SDK Python 1.x. Solo expone list_seats (GET /seats) y queue_status (GET /queue). No hay compras, admisión ni pagos para el agente. Usa el token de un usuario normal de Cognito. Si omitiste las fases 6 y 7, crea primero el usuario mcp-lab con el comando de la fase 6.

Usa $edge si hiciste la fase 7 (el endpoint directo ya responde 403) o $api si no:
```powershell
$env:LAB_API_URL = $edge   # o $api
$env:LAB_ID_TOKEN = & $py scripts/get_id_token.py --username mcp-lab
& $py scripts/mcp_smoke.py
Remove-Item Env:LAB_ID_TOKEN
Remove-Item Env:LAB_API_URL
```

No uses echo con el token ni lo incluyas en capturas o Git. Esperado: ocho asientos (uno SOLD si ejecutaste demo), queue_status NOT_JOINED y PASS. La prueba no usa un LLM: no afirmes que un agente autónomo compró entradas. Captura 14: herramientas y respuesta de inventario.

Extensión futura: un host MCP podría ofrecer estas herramientas a un agente. Cualquier escritura debería pasar por el mismo flujo de fila y reserva, con confirmación humana, alcance reducido y límites de gasto.

## 9. Matriz de evidencias (30 a 60 min)
Guarda capturas y archivos JSON en evidence/ (ignorada por Git). Antes de publicar, anonimiza IDs de cuenta, endpoints, dominios de CloudFront, JWT, sub, ARN y usuarios.
- [ ] Pruebas locales (24 OK)
- [ ] Diagrama
- [ ] CloudFormation y rutas
- [ ] Llamadas directas E1 a E7 (evidencia central)
- [ ] Concurrencia concluyente y compra idempotente
- [ ] Logs con motivos de cancelación
- [ ] WAF regional (si se desplegó)
- [ ] CloudFront y WAF de borde con edge-check
- [ ] MCP contra la API real
- [ ] Costos observados y limpieza

Los resultados esperados de esta guía no son evidencia de ejecución real.

## 10. Limpieza (20 a 40 min)
Elimina en este orden y espera cada pila:
```powershell
aws cloudformation delete-stack --stack-name $env:LAB_EDGE_STACK --region us-east-1
aws cloudformation wait stack-delete-complete --stack-name $env:LAB_EDGE_STACK --region us-east-1
aws cloudformation delete-stack --stack-name secure-tickets-waf
aws cloudformation wait stack-delete-complete --stack-name secure-tickets-waf
sam delete --stack-name $env:LAB_STACK --region us-east-1
```

La pila del borde tarda más porque CloudFormation primero deshabilita la distribución. En la ejecución del 29 de diciembre de 2026 tardó 3 min 39 s (borrado más espera, medido con Measure-Command). Omite las pilas que no creaste. Revisa CloudFormation, CloudFront, WAF (alcance global y regional), API Gateway, Lambda, Cognito, DynamoDB, CloudWatch Logs y S3. No elimines el bucket aws-sam-cli-managed-default si otros proyectos lo usan. Revisa Billing en los días siguientes. Captura 15: DELETE_COMPLETE sin información privada.

## 11. Troubleshooting
| Síntoma | Qué hacer |
|---|---|
| sam no reconocido | Instala SAM CLI oficial y reabre PowerShell |
| ExpiredToken o acceso denegado | Repite aws login (o aws sso login); verifica cuenta, región y permisos |
| MissingDependencyException: botocore[crt] | Instala requirements otra vez: `& $py -m pip install -r scripts/requirements.txt` |
| argument --stack-name: expected one argument | La variable $env:LAB_STACK quedó vacía (ventana nueva de PowerShell): vuelve a definir las variables de la sección 1.1 |
| sam deploy --guided repite el prompt de OriginVerifySecret | Sal con Ctrl+C y usa el comando no guiado de la sección 3 |
| sam deploy no encuentra credenciales con aws login | Usa el perfil secure-lab-process de la sección 1.1 con `--profile secure-lab-process` |
| Error al crear un stack | Revisa CloudFormation Events; no deshabilites rollback sin motivo |
| edge.yaml falla por la región | Despliega con --region us-east-1 |
| 401 | Revisa que uses un ID token vigente del pool correcto |
| NotAuthorizedException o "Sign-in failed" en waf-check o edge-check | El usuario no existe con ese nombre exacto (por ejemplo, se creó como "mcp-lab." con un punto) o la contraseña no coincide: crea mcp-lab otra vez con create-user |
| 403 sin cuerpo JSON por CloudFront | Es el WAF de borde: revisa reglas y la cabecera de prueba |
| 403 ORIGIN_NOT_ALLOWED | Llamaste al endpoint regional después de la fase 7: usa --via edge |
| 403 de API Gateway a través de CloudFront | Revisa la política AllViewerExceptHostHeader y el OriginPath /lab |
| 409 STATE_CONFLICT | Una condición de negocio no se cumplió; es esperado en concurrencia |
| 409 TRANSACTION_CONFLICT | Otra transacción tocaba el mismo ítem; se puede reintentar |
| 500 con decision UNEXPECTED en logs | Bug o problema operativo en la transacción; revisa el motivo registrado |
| demo falla en "Queue status" con PENDING (v0.2) | Una entrada PENDING de direct-calls fue admitida en lugar de tu usuario. Desde v0.2.1 demo admite solo a sus propios usuarios. En v0.2: espera 20 minutos o borra el ítem Q# en Explore items |
| Concurrency INCONCLUSIVE | Repite demo en una pila nueva antes de publicar |
| Sin asientos disponibles | Elimina y recrea tu pila |
| Queue expired | Crea un usuario nuevo; no cambies vencimientos |
| MCP no arranca | Instala requirements, usa SDK 1.x, token vigente y la URL correcta |

## 12. Decisiones y límites técnicos
- Una sola Lambda mantiene costos y complejidad bajos. En producción conviene separar funciones y permisos.
- Cognito usa flujo de contraseña sin secreto de cliente solo para el lab. En web real usa OAuth con PKCE, scopes, control de sesión y MFA.
- La fila es simulada con un operador y un scan de DynamoDB. No ofrece orden estricto ni protección ante muchas identidades.
- La cabecera secreta de origen es un control didáctico. Ver 7.5.
- No se afirma que WAF evite bots: la tasa por IP y la cabecera de prueba muestran capas distintas.
- No hay prueba de carga ni evaluación de falsos positivos.
- El MCP es local, de lectura y usa un JWT efímero.
- Las 24 pruebas locales pasaron. No se desplegó nada en AWS al preparar esta versión: los resultados en la nube son hipótesis verificables. Valida en tu cuenta antes de publicar.

## Fuentes oficiales y lecturas recomendadas
- OWASP API6:2023: https://api-security.owasp.org/editions/2023/en/0xa6-unrestricted-access-to-sensitive-business-flows/
- SAM y Cognito: https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/serverless-controlling-access-to-apis-cognito-user-pool.html
- SAM deploy: https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/using-sam-cli-deploy.html
- DynamoDB TransactWriteItems: https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html
- Motivos de cancelación en boto3: https://docs.aws.amazon.com/botocore/latest/reference/services/dynamodb/client/exceptions/TransactionCanceledException.html
- AWS WAF en REST API: https://docs.aws.amazon.com/apigateway/latest/developerguide/apigateway-control-access-aws-waf.html
- WAF rate-based: https://docs.aws.amazon.com/waf/latest/APIReference/API_RateBasedStatement.html
- AWS::WAFv2::WebACL (alcance CLOUDFRONT en us-east-1): https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-wafv2-webacl.html
- Políticas de caché administradas: https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-managed-cache-policies.html
- Políticas de solicitud al origen administradas: https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-managed-origin-request-policies.html
- Reenviar Authorization desde CloudFront: https://repost.aws/knowledge-center/cloudfront-authorization-header
- Cabeceras personalizadas hacia el origen: https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/add-origin-custom-headers.html
- Precios de WAF: https://aws.amazon.com/waf/pricing/
- Nuevo modelo de precios de WAF: https://aws.amazon.com/blogs/security/introducing-aws-waf-simplified-pricing/
- Capa gratuita de CloudFront: https://aws.amazon.com/blogs/aws/aws-free-tier-data-transfer-expansion-100-gb-from-regions-and-1-tb-from-amazon-cloudfront-per-month/
- AWS CLI con SSO: https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html
- MCP Python SDK: https://github.com/modelcontextprotocol/python-sdk
