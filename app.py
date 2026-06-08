from flask import Flask, render_template, jsonify, request, send_file
from enviar_correo import enviar_notificacion 
from datetime import datetime
app = Flask(__name__)

@app.route('/')
def index():
    return render_template('dashboard.html')

# 1. LA RUTA DE BÚSQUEDA (Debe estar arriba de app.run)
@app.route('/buscar', methods=['GET'])
def buscar_cliente():
    termino = request.args.get('q', '')
    if not termino:
        return jsonify({"error": "Término vacío"}), 400
        
    try:
        import mysql.connector
        conexion = mysql.connector.connect(
            host="localhost", user="root", password="", database="semapa_relacional"
        )
        cursor = conexion.cursor(dictionary=True)
        query = """
            SELECT c.numero_contrato, c.titular_contrato, c.correo_electronico, m.medidor_iot
            FROM contratos c
            JOIN medidores m ON c.medidor_iot = m.medidor_iot
            WHERE c.numero_contrato LIKE %s OR c.titular_contrato LIKE %s OR m.medidor_iot LIKE %s
            LIMIT 5
        """
        like_termino = f"%{termino}%"
        cursor.execute(query, (like_termino, like_termino, like_termino))
        resultados = cursor.fetchall()
        conexion.close()
        return jsonify(resultados)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# 2. LA RUTA DE CORREOS
@app.route('/enviar-notificacion', methods=['GET'])
def webhook_correo():
    numero_contrato = request.args.get('contrato')
    origen = request.args.get('origen') # Para saber si el clic viene del buscador o del mapa
    
    estado = "error"
    mensaje = "Falta el número de contrato"
    
    if numero_contrato:
        print(f"Ejecutando envío para: {numero_contrato}")
        resultado = enviar_notificacion(numero_contrato, origen)
        estado = resultado.get('status', 'error')
        mensaje = resultado.get('mensaje', 'Error desconocido')
    
    # Si el clic viene de la barra de búsqueda, devolvemos JSON
    if origen == 'buscador':
        return jsonify({"status": estado, "mensaje": mensaje})
    
    # Si el clic viene del mapa, devolvemos la pantalla HTML con SweetAlert
    html = f"""
    <!DOCTYPE html>
    <html lang="es">
    <head>
        <meta charset="UTF-8">
        <title>Notificación SEMAPA</title>
        <script src="https://cdn.jsdelivr.net/npm/sweetalert2@11"></script>
    </head>
    <body style="background-color: #F4F7F6;">
        <script>
            Swal.fire({{
                title: '{ "¡Enviado!" if estado == "success" else "Atención" }',
                text: '{mensaje}',
                icon: '{estado}',
                confirmButtonColor: '#005A9C',
                allowOutsideClick: false
            }}).then(() => {{
                window.close();
            }});
        </script>
    </body>
    </html>
    """
    return html

import time

# 1. Creamos un diccionario global para guardar en caché los resultados
cache_dashboard = {}
TIEMPO_EXPIRACION_SEGUNDOS = 300 # El caché durará 5 minutos

@app.route('/api/graficos', methods=['GET'])
def api_graficos():
    from flask import request, jsonify
    subalcaldia_filtro = request.args.get('subalcaldia', 'Todo')

    # 2. SISTEMA DE CACHÉ: Revisamos si ya tenemos los datos calculados
    tiempo_actual = time.time()
    if subalcaldia_filtro in cache_dashboard:
        datos_guardados, timestamp_guardado = cache_dashboard[subalcaldia_filtro]
        # Si no han pasado 5 minutos, devolvemos el caché inmediatamente (tarda 0.01 segundos)
        if (tiempo_actual - timestamp_guardado) < TIEMPO_EXPIRACION_SEGUNDOS:
            return jsonify(datos_guardados)

    # --- SI NO HAY CACHÉ, HACEMOS EL CÁLCULO PESADO ---
    
    # MySQL: Obtener medidores
    import mysql.connector
    conexion = mysql.connector.connect(host="localhost", user="root", password="", database="semapa_relacional")
    cursor = conexion.cursor(dictionary=True)

    if subalcaldia_filtro != 'Todo':
        cursor.execute("""
            SELECT d.zona, c.medidor_iot
            FROM distritos d
            JOIN infraestructura i ON d.zona = i.zona
            JOIN contratos c ON i.numero_catastro = c.numero_catastro
            WHERE d.sub_alcaldia = %s
        """, (subalcaldia_filtro,))
    else:
        cursor.execute("""
            SELECT d.zona, c.medidor_iot
            FROM distritos d
            JOIN infraestructura i ON d.zona = i.zona
            JOIN contratos c ON i.numero_catastro = c.numero_catastro
        """)

    registros = cursor.fetchall()
    conexion.close()

    zonas_dict = {}
    total_medidores = 0
    for reg in registros:
        zona = reg['zona']
        medidor = reg['medidor_iot']
        if zona not in zonas_dict:
            zonas_dict[zona] = []
        if medidor:
            zonas_dict[zona].append(medidor)
            total_medidores += 1

    # Cassandra: Consulta Concurrente
    from cassandra.cluster import Cluster
    from cassandra.query import dict_factory
    from cassandra.concurrent import execute_concurrent_with_args
    
    cluster = Cluster(['127.0.0.1'], port=9042)
    session = cluster.connect('semapa_iot')
    session.row_factory = dict_factory

    consumo_por_zona = {}
    consumo_total_ciudad = 0

    sentencia = session.prepare("SELECT fechahoralectura, lecturaactual, lecturaanterior FROM lecturas_iot WHERE medidor_iot = ?")

    for zona, medidores in zonas_dict.items():
        consumo_zona = 0
        parametros = [(m,) for m in medidores]
        
        resultados = execute_concurrent_with_args(session, sentencia, parametros, concurrency=100)
        
        for exito, filas in resultados:
            if exito and filas:
                ultima = max(filas, key=lambda x: x['fechahoralectura'])
                consumo_zona += (ultima['lecturaactual'] - ultima['lecturaanterior'])
                
        consumo_por_zona[zona] = consumo_zona
        consumo_total_ciudad += consumo_zona

    cluster.shutdown()

    # Formateo de datos
    zonas_ordenadas = sorted(consumo_por_zona.items(), key=lambda x: x[1], reverse=True)[:5]
    zonas_labels = [z[0] for z in zonas_ordenadas]
    zonas_datos = [z[1] for z in zonas_ordenadas]

    datos_finales = {
        "meses": ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago"], 
        "consumo": [450, 480, 800, 750, 320, 600, 520, 810], 
        "kpis": {
            "consumo_total": f"{consumo_total_ciudad:,.0f}".replace(',', '.'),
            "reportando": f"{total_medidores:,.0f}".replace(',', '.'),
            "errores": "0" 
        },
        "zonas_labels": zonas_labels if zonas_labels else ["Sin Datos"],
        "zonas_datos": zonas_datos if zonas_datos else [0]
    }

    # 3. GUARDAR EN CACHÉ antes de enviar la respuesta
    cache_dashboard[subalcaldia_filtro] = (datos_finales, tiempo_actual)

    return jsonify(datos_finales)

@app.route('/api/app-movil/buscar', methods=['GET'])
def app_movil_buscar():
    medidor = request.args.get('medidor')
    if not medidor:
        return jsonify({"error": "Falta el medidor"}), 400

    datos = {}
    
    # 1. Buscar Cliente en MySQL
    import mysql.connector
    try:
        conexion = mysql.connector.connect(host="localhost", user="root", password="", database="semapa_relacional")
        cursor = conexion.cursor(dictionary=True)
        # Asumimos que la dirección la armamos con la zona u otro campo de infraestructura
        cursor.execute("""
            SELECT c.titular_contrato, d.zona as direccion 
            FROM contratos c
            LEFT JOIN infraestructura i ON c.numero_catastro = i.numero_catastro
            LEFT JOIN distritos d ON i.zona = d.zona
            WHERE c.medidor_iot = %s LIMIT 1
        """, (medidor,))
        cliente = cursor.fetchone()
        conexion.close()
        
        if not cliente:
            return jsonify({"error": "Medidor no encontrado en el sistema."}), 404
            
        datos['cliente'] = cliente['titular_contrato']
        datos['direccion'] = cliente['direccion'] or "Dirección no registrada"
        
    except Exception as e:
        return jsonify({"error": f"Error BD Relacional: {e}"}), 500

    # 2. Buscar Última Lectura en Cassandra
    from cassandra.cluster import Cluster
    from cassandra.query import dict_factory
    try:
        cluster = Cluster(['127.0.0.1'], port=9042)
        session = cluster.connect('semapa_iot')
        session.row_factory = dict_factory
        
        query = "SELECT lecturaactual FROM lecturas_iot WHERE medidor_iot = %s"
        lecturas = list(session.execute(query, (medidor,)))
        cluster.shutdown()

        if lecturas:
            ultima = max(lecturas, key=lambda x: x.get('fechahoralectura', datetime.min))
            datos['lectura_anterior'] = ultima['lecturaactual']
        else:
            datos['lectura_anterior'] = 0 # Si es medidor nuevo

    except Exception as e:
        return jsonify({"error": f"Error Cassandra: {e}"}), 500

    return jsonify(datos)

@app.route('/api/app-movil/registrar', methods=['POST'])
def app_movil_registrar():
    data = request.json
    medidor = data.get('medidor')
    lectura_actual = int(data.get('lectura_actual'))
    lectura_anterior = int(data.get('lectura_anterior'))
    
    from cassandra.cluster import Cluster
    try:
        cluster = Cluster(['127.0.0.1'], port=9042)
        session = cluster.connect('semapa_iot')
        
        # Insertamos el nuevo registro con la fecha y hora actual
        query = """
            INSERT INTO lecturas_iot (medidor_iot, fechahoralectura, lecturaactual, lecturaanterior) 
            VALUES (%s, %s, %s, %s)
        """
        fecha_ahora = datetime.now()
        session.execute(query, (medidor, fecha_ahora, lectura_actual, lectura_anterior))
        cluster.shutdown()
        
        return jsonify({"status": "success", "mensaje": "Lectura registrada correctamente."})
    except Exception as e:
        return jsonify({"error": f"Error al guardar: {e}"}), 500

@app.route('/lecturador')
def vista_lecturador():
    return send_file('lecturador.html') # O render_template si usas la carpeta templates

# --- RUTAS PARA EL TÓTEM DE AUTOSERVICIO ---

@app.route('/totem')
def vista_totem():
    # Asegúrate de que totem.html esté en la carpeta 'templates'
    return send_file('totem.html')

@app.route('/api/totem/consultar', methods=['POST'])
def consultar_totem():
    data = request.json
    contrato = data.get('contrato')
    
    if not contrato:
        return jsonify({"error": "Debe ingresar un número de contrato."}), 400
        
    try:
        # 1. Consultar MySQL para datos del cliente, CI y Tarifario
        import mysql.connector
        conexion = mysql.connector.connect(host="localhost", user="root", password="", database="semapa_relacional")
        cursor = conexion.cursor(dictionary=True)
        
        # Agregamos ci_titular a la consulta como lo solicitaste
        cursor.execute("""
            SELECT c.titular_contrato, c.ci_titular, c.medidor_iot, c.categoria,
                   t.fijo_m3_mes, t.rango_13_25, t.rango_26_50, t.rango_51_75, 
                   t.rango_76_100, t.rango_101_150, t.rango_mas_151
            FROM contratos c
            JOIN tarifario t ON c.subcategoria = t.subcategoria 
            WHERE c.numero_contrato = %s
        """, (contrato,))
        cliente = cursor.fetchone()
        conexion.close()
        
        if not cliente:
            return jsonify({"error": "Contrato no encontrado en el sistema."}), 404
            
        # 2. Consultar Cassandra para la última lectura
        from cassandra.cluster import Cluster
        from cassandra.query import dict_factory
        cluster = Cluster(['127.0.0.1'], port=9042)
        session = cluster.connect('semapa_iot')
        session.row_factory = dict_factory
        
        query = "SELECT fechahoralectura, lecturaactual, lecturaanterior FROM lecturas_iot WHERE medidor_iot = %s"
        lecturas = list(session.execute(query, (cliente['medidor_iot'],)))
        cluster.shutdown()
        
        if lecturas:
            ultima = max(lecturas, key=lambda x: x['fechahoralectura'])
            lectura_actual = ultima['lecturaactual']
            lectura_anterior = ultima['lecturaanterior']
            consumo_m3 = lectura_actual - lectura_anterior
        else:
            lectura_actual = 0
            lectura_anterior = 0
            consumo_m3 = 0
            
        # 3. Cálculo de deuda (IDÉNTICO a tu archivo enviar_correo.py)
        importe_agua = float(cliente['fijo_m3_mes']) 
        
        if consumo_m3 > 150:
            importe_agua += (13 * float(cliente['rango_13_25'])) + \
                            (25 * float(cliente['rango_26_50'])) + \
                            (25 * float(cliente['rango_51_75'])) + \
                            (25 * float(cliente['rango_76_100'])) + \
                            (50 * float(cliente['rango_101_150'])) + \
                            ((consumo_m3 - 150) * float(cliente['rango_mas_151']))
        elif consumo_m3 > 100:
            importe_agua += (13 * float(cliente['rango_13_25'])) + \
                            (25 * float(cliente['rango_26_50'])) + \
                            (25 * float(cliente['rango_51_75'])) + \
                            (25 * float(cliente['rango_76_100'])) + \
                            ((consumo_m3 - 100) * float(cliente['rango_101_150']))
        elif consumo_m3 > 75:
            importe_agua += (13 * float(cliente['rango_13_25'])) + \
                            (25 * float(cliente['rango_26_50'])) + \
                            (25 * float(cliente['rango_51_75'])) + \
                            ((consumo_m3 - 75) * float(cliente['rango_76_100']))
        elif consumo_m3 > 50:
            importe_agua += (13 * float(cliente['rango_13_25'])) + \
                            (25 * float(cliente['rango_26_50'])) + \
                            ((consumo_m3 - 50) * float(cliente['rango_51_75']))
        elif consumo_m3 > 25:
            importe_agua += (13 * float(cliente['rango_13_25'])) + \
                            ((consumo_m3 - 25) * float(cliente['rango_26_50']))
        elif consumo_m3 > 12:
            importe_agua += ((consumo_m3 - 12) * float(cliente['rango_13_25']))
            
        importe_agua = round(importe_agua, 2)
        importe_alcantarillado = round(importe_agua * 0.80, 2)
        total_pagar = round(importe_agua + importe_alcantarillado, 2)
        
        # Devolver los datos al Frontend
        return jsonify({
            "status": "success",
            "titular": cliente['titular_contrato'],
            "ci": cliente['ci_titular'],
            "lectura_anterior": lectura_anterior,
            "lectura_actual": lectura_actual,
            "consumo": consumo_m3,
            "total_pagar": f"{total_pagar:.2f}"
        })
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# 3. EL ARRANQUE DEL SERVIDOR (Siempre al final)
if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)