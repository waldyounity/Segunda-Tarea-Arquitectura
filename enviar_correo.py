import smtplib
from email.message import EmailMessage
import mysql.connector
import os
from datetime import datetime
from cassandra.cluster import Cluster
from cassandra.query import dict_factory
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.units import mm
from reportlab.lib.colors import HexColor, black, white

REMITENTE = "waldhur@gmail.com"
PASSWORD_APP = "yszg tkpx hlwl cfou"

# Colores corporativos
AZUL_CLARO = HexColor('#85C1E9')
AMARILLO = HexColor('#F1C40F')
AZUL_TEXTO = HexColor('#1B4F72')

def obtener_datos_completos(contrato):
    datos = {}
    try:
        # 1. MySQL: Hacemos JOIN con el tarifario oficial
        conexion = mysql.connector.connect(host="localhost", user="root", password="", database="semapa_relacional")
        cursor = conexion.cursor(dictionary=True)
        
        # Nota: Asumo que en 'contratos' guardas la subcategoría (R1, R2, C, etc.) en un campo. 
        # Si lo guardas en 'categoria', cambia "c.subcategoria = t.subcategoria" por "c.categoria = t.subcategoria"
        cursor.execute("""
            SELECT c.titular_contrato, c.correo_electronico, c.medidor_iot, c.categoria,
                   t.fijo_m3_mes, t.rango_13_25, t.rango_26_50, t.rango_51_75, 
                   t.rango_76_100, t.rango_101_150, t.rango_mas_151
            FROM contratos c
            JOIN tarifario t ON c.subcategoria = t.subcategoria 
            WHERE c.numero_contrato = %s
        """, (contrato,))
        cliente = cursor.fetchone()
        conexion.close()

        if not cliente: 
            return None
        datos.update(cliente)

        # 2. Cassandra: Obtener lecturas
        cluster = Cluster(['127.0.0.1'], port=9042)
        session = cluster.connect('semapa_iot')
        session.row_factory = dict_factory
        
        query = "SELECT fechahoralectura, lecturaactual, lecturaanterior FROM lecturas_iot WHERE medidor_iot = %s"
        lecturas = list(session.execute(query, (datos['medidor_iot'],)))
        cluster.shutdown()

        if lecturas:
            ultima = max(lecturas, key=lambda x: x['fechahoralectura'])
            datos['lectura_actual'] = ultima['lecturaactual']
            datos['lectura_anterior'] = ultima['lecturaanterior']
            datos['fecha_lectura'] = ultima['fechahoralectura'].strftime('%d/%m/%Y')
            datos['consumo_m3'] = ultima['lecturaactual'] - ultima['lecturaanterior']
        else:
            datos['lectura_actual'] = 0
            datos['lectura_anterior'] = 0
            datos['fecha_lectura'] = datetime.now().strftime('%d/%m/%Y')
            datos['consumo_m3'] = 0

        # 3. Matemáticas de Tarifas Reales (Escalonadas según tu BD)
        consumo = datos['consumo_m3']
        # El costo base cubre de 0 a 12 m3
        importe_agua = float(datos['fijo_m3_mes']) 
        
        # Cobro por bloques de excedente
        if consumo > 150:
            importe_agua += (13 * float(datos['rango_13_25'])) + \
                            (25 * float(datos['rango_26_50'])) + \
                            (25 * float(datos['rango_51_75'])) + \
                            (25 * float(datos['rango_76_100'])) + \
                            (50 * float(datos['rango_101_150'])) + \
                            ((consumo - 150) * float(datos['rango_mas_151']))
        elif consumo > 100:
            importe_agua += (13 * float(datos['rango_13_25'])) + \
                            (25 * float(datos['rango_26_50'])) + \
                            (25 * float(datos['rango_51_75'])) + \
                            (25 * float(datos['rango_76_100'])) + \
                            ((consumo - 100) * float(datos['rango_101_150']))
        elif consumo > 75:
            importe_agua += (13 * float(datos['rango_13_25'])) + \
                            (25 * float(datos['rango_26_50'])) + \
                            (25 * float(datos['rango_51_75'])) + \
                            ((consumo - 75) * float(datos['rango_76_100']))
        elif consumo > 50:
            importe_agua += (13 * float(datos['rango_13_25'])) + \
                            (25 * float(datos['rango_26_50'])) + \
                            ((consumo - 50) * float(datos['rango_51_75']))
        elif consumo > 25:
            importe_agua += (13 * float(datos['rango_13_25'])) + \
                            ((consumo - 25) * float(datos['rango_26_50']))
        elif consumo > 12:
            importe_agua += ((consumo - 12) * float(datos['rango_13_25']))

        datos['importe_agua'] = round(importe_agua, 2)
        datos['importe_alcantarillado'] = round(datos['importe_agua'] * 0.80, 2) # 80% sobre el valor del agua
        datos['total_pagar'] = round(datos['importe_agua'] + datos['importe_alcantarillado'], 2)

        return datos
    except Exception as e:
        print(f"Error en BD: {e}")
        return None

def generar_pdf_estilizado(datos, nombre_archivo, contrato, tipo="media_carta"):
    if tipo == "media_carta":
        ancho, alto = landscape(letter)
        c = canvas.Canvas(nombre_archivo, pagesize=(ancho, alto))
        
        c.setFont("Helvetica-Bold", 16)
        c.drawCentredString(ancho/2, alto - 40, "AVISO DE COBRANZA")
        c.setFont("Helvetica", 10)
        c.drawCentredString(ancho/2, alto - 55, "Por Servicios de Agua Potable y Alcantarillado - SEMAPA")
        c.setFont("Helvetica-Bold", 9)
        c.drawCentredString(ancho/2, alto - 70, "NO VÁLIDO PARA CRÉDITO FISCAL")
        
        def draw_box(x, y, w, h, title, value, bg_color=AZUL_CLARO):
            c.setFillColor(bg_color)
            c.rect(x, y, w, h, fill=1, stroke=1)
            c.setFillColor(black)
            c.setFont("Helvetica-Bold", 9)
            c.drawString(x + 5, y + 4, title)
            c.setFillColor(white)
            c.rect(x + w, y, 200 if w < 100 else w * 1.5, h, fill=1, stroke=1)
            c.setFillColor(black)
            c.setFont("Helvetica-Bold", 10)
            c.drawString(x + w + 5, y + 4, str(value))

        draw_box(40, alto - 120, 80, 15, "NOMBRE:", datos['titular_contrato'][:40])
        
        c.setFillColor(AMARILLO)
        c.rect(ancho - 200, alto - 100, 150, 15, fill=1, stroke=1)
        c.setFillColor(black)
        c.drawCentredString(ancho - 125, alto - 96, "CÓDIGO ASOCIADO")
        c.setFillColor(AMARILLO)
        c.rect(ancho - 200, alto - 115, 150, 15, fill=1, stroke=1)
        c.setFillColor(black)
        c.drawCentredString(ancho - 125, alto - 111, contrato)
        
        draw_box(ancho - 320, alto - 140, 70, 15, "CATEGORÍA", datos.get('categoria', 'Residencial'))
        draw_box(ancho - 200, alto - 140, 100, 15, "FECHA EMISIÓN", datetime.now().strftime('%d/%m/%Y'))
        
        # DATOS REALES DE CASSANDRA EN LA GRILLA
        c.setFillColor(AZUL_CLARO)
        c.rect(40, alto - 190, 250, 15, fill=1, stroke=1)
        c.setFillColor(black)
        c.drawString(45, alto - 186, "FECHA LECTURA        LECTURA        CONSUMO m3")
        c.rect(40, alto - 205, 250, 15, fill=0, stroke=1)
        
        # Inyección dinámica
        fila_lectura = f"ACT  {datos['fecha_lectura']}         {datos['lectura_actual']}                   {datos['consumo_m3']}"
        c.drawString(45, alto - 201, fila_lectura)
        
        c.setFillColor(AZUL_CLARO)
        c.rect(310, alto - 190, 150, 15, fill=1, stroke=1)
        c.setFillColor(black)
        c.drawCentredString(385, alto - 186, "DEUDA ATRASADA Bs.")
        c.rect(310, alto - 205, 150, 15, fill=0, stroke=1)
        c.setFont("Helvetica-Bold", 12)
        c.drawCentredString(385, alto - 202, f"{datos['total_pagar']:.2f}")

        c.setFillColor(AMARILLO)
        c.rect(ancho - 200, alto - 190, 150, 15, fill=1, stroke=1)
        c.setFillColor(black)
        c.setFont("Helvetica-Bold", 10)
        c.drawCentredString(ancho - 125, alto - 186, "CORTE: SI" if datos['total_pagar'] > 200 else "CORTE: NO")
        
        c.setFillColor(AZUL_CLARO)
        c.rect(40, alto - 260, 420, 15, fill=1, stroke=1)
        c.setFillColor(black)
        c.drawCentredString(250, alto - 256, "DATOS DE LA FACTURA")
        c.rect(40, alto - 320, 420, 60, fill=0, stroke=1)
        c.setFont("Helvetica", 9)
        c.drawString(45, alto - 275, f"1      SERV. AGUA POTABLE..................................... {datos['importe_agua']:.2f}")
        c.drawString(45, alto - 290, f"2      SERV. ALC. SANITARIO.................................... {datos['importe_alcantarillado']:.2f}")
        
        c.setFillColor(AZUL_CLARO)
        c.rect(40, alto - 340, 320, 20, fill=1, stroke=1)
        c.setFillColor(black)
        c.setFont("Helvetica-Bold", 12)
        c.drawString(45, alto - 334, "IMPORTE TOTAL FACTURA Bs.")
        c.rect(360, alto - 340, 100, 20, fill=0, stroke=1)
        c.drawString(390, alto - 334, f"{datos['total_pagar']:.2f}")

    else:
        # FORMATO ROLLO CON DATOS REALES
        ancho, alto = 80*mm, 160*mm
        c = canvas.Canvas(nombre_archivo, pagesize=(ancho, alto))
        
        c.setFont("Helvetica-Bold", 16)
        c.drawCentredString(ancho/2, alto - 15*mm, "SEMAPA")
        c.setFont("Helvetica", 10)
        c.drawCentredString(ancho/2, alto - 22*mm, "PREAVISO DE CONSUMO")
        
        c.setDash(2, 2)
        c.line(5*mm, alto - 28*mm, ancho - 5*mm, alto - 28*mm)
        c.setDash(1, 0) 
        
        c.setFont("Helvetica-Bold", 9)
        c.drawString(5*mm, alto - 35*mm, "CONTRATO:")
        c.setFont("Helvetica", 9)
        c.drawString(30*mm, alto - 35*mm, contrato)
        
        c.setFont("Helvetica-Bold", 9)
        c.drawString(5*mm, alto - 42*mm, "TITULAR:")
        c.setFont("Helvetica", 9)
        c.drawString(30*mm, alto - 42*mm, datos['titular_contrato'][:20]) 
        
        c.setFont("Helvetica-Bold", 9)
        c.drawString(5*mm, alto - 49*mm, "CONSUMO m3:")
        c.setFont("Helvetica", 9)
        c.drawString(30*mm, alto - 49*mm, str(datos['consumo_m3'])) 

        c.setDash(2, 2)
        c.line(5*mm, alto - 55*mm, ancho - 5*mm, alto - 55*mm)
        c.setDash(1, 0)
        
        c.drawString(5*mm, alto - 63*mm, "Agua Potable:")
        c.drawRightString(ancho - 5*mm, alto - 63*mm, f"Bs. {datos['importe_agua']:.2f}")
        c.drawString(5*mm, alto - 70*mm, "Alcantarillado:")
        c.drawRightString(ancho - 5*mm, alto - 70*mm, f"Bs. {datos['importe_alcantarillado']:.2f}")
        
        c.setFillColor(AZUL_TEXTO)
        c.rect(5*mm, alto - 85*mm, ancho - 10*mm, 10*mm, fill=1, stroke=0)
        c.setFillColor(white)
        c.setFont("Helvetica-Bold", 12)
        c.drawString(7*mm, alto - 82*mm, "TOTAL:")
        c.drawRightString(ancho - 7*mm, alto - 82*mm, f"Bs. {datos['total_pagar']:.2f}")
        
        c.setFillColor(black)
        c.setFont("Helvetica", 8)
        c.drawCentredString(ancho/2, 20*mm, "¡Cuide el agua, es vida!")
        c.drawCentredString(ancho/2, 15*mm, "Pague a tiempo y evite cortes.")

    c.save()
    return nombre_archivo

def enviar_notificacion(contrato, origen):
    datos = obtener_datos_completos(contrato)
    
    if not datos or not datos['correo_electronico']:
        return {"status": "error", "mensaje": "Cliente o correo no encontrado"}

    destinatario = datos['correo_electronico']
    nombre = datos['titular_contrato']

    msg = EmailMessage()
    msg['From'] = REMITENTE
    msg['To'] = destinatario

    if origen == "buscador":
        msg['Subject'] = f"Aviso de Cobranza SEMAPA - Contrato {contrato}"
        msg.set_content(f"Estimado/a {nombre},\n\nAdjunto a este correo encontrará su Aviso de Cobranza correspondiente al último periodo de lectura.\n\nConsumo registrado: {datos['consumo_m3']} m3.\nTotal a pagar: Bs. {datos['total_pagar']:.2f}.\n\n¡El agua es vida!\nEquipo Comercial SEMAPA.")
        
        pdf_media = generar_pdf_estilizado(datos, f"Aviso_{contrato}.pdf", contrato, "media_carta")
        pdf_rollo = generar_pdf_estilizado(datos, f"Ticket_{contrato}.pdf", contrato, "rollo")
        
        for archivo in [pdf_media, pdf_rollo]:
            with open(archivo, 'rb') as f:
                pdf_data = f.read()
            msg.add_attachment(pdf_data, maintype='application', subtype='pdf', filename=archivo)
            os.remove(archivo) 
            
    else: 
        msg['Subject'] = "Alerta de Consumo Inusual - SEMAPA IoT"
        msg.set_content(f"Hola {nombre},\n\nHemos detectado un consumo inusual de {datos['consumo_m3']} m3 en tu medidor a través de nuestro sistema de telemetría. Por favor, revisa tus instalaciones para descartar fugas.\n\nSaludos,\nCentro de Monitoreo SEMAPA.")

    try:
        server = smtplib.SMTP_SSL('smtp.gmail.com', 465)
        server.login(REMITENTE, PASSWORD_APP)
        server.send_message(msg)
        server.quit()
        return {"status": "success", "mensaje": f"Correos enviados exitosamente"}
    except Exception as e:
        return {"status": "error", "mensaje": str(e)}