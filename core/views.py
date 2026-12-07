from io import BytesIO
from functools import wraps
import re
import calendar
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.http import HttpResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, Prefetch, Q, Sum
from django.urls import reverse
from django.utils import timezone
from datetime import date, datetime, timedelta
from urllib.parse import urlencode
from xml.sax.saxutils import escape
from .horarios import HORA_FIN_ASISTENCIA, HORA_INICIO_ASISTENCIA
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Image as PDFImage
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from django.views.decorators.http import require_POST
from .models import *
from .forms import *

OPCIONES_DESCANSO = [
    'Durmió durante toda la siesta',
    'Durmió parte de la siesta',
    'No durmió',
    'Se despertó antes de terminar la siesta',
]
OPCIONES_DESAYUNO = [
    'Comió 30 % de la porción',
    'Comió 50 % de la porción',
    'Comió al 100 %',
]


def respuesta_pdf(buffer, filename):
    contenido = buffer.getvalue()
    FileSystemStorage(location=settings.REPORTS_ROOT).save(
        filename,
        ContentFile(contenido),
    )
    response = HttpResponse(contenido, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def dibujar_encabezado_reporte(canvas, _document, image_y=None):
    canvas.saveState()
    image_size = 52
    if image_y is None:
        image_y = A4[1] - 90
    image_paths = (
        settings.BASE_DIR / 'static' / 'images' / 'encabezado-bebes.png',
        settings.BASE_DIR / 'static' / 'images' / 'encabezado-movil.png',
    )
    for image_path, x in zip(image_paths, (24, A4[0] - 24 - image_size)):
        canvas.drawImage(
            str(image_path),
            x,
            image_y,
            width=image_size,
            height=image_size,
            preserveAspectRatio=True,
            anchor='c',
        )
    logo_size = 72
    canvas.drawImage(
        str(settings.BASE_DIR / 'static' / 'images' / 'logo-pecositos.png'),
        (A4[0] - logo_size) / 2,
        image_y,
        width=logo_size,
        height=logo_size,
        preserveAspectRatio=True,
        anchor='c',
        mask='auto',
    )
    canvas.restoreState()


def dibujar_encabezado_reporte_detallado(canvas, document):
    dibujar_encabezado_reporte(canvas, document, image_y=A4[1] - 88)


def crear_tabla_pdf(encabezados, filas, anchos):
    styles = getSampleStyleSheet()
    estilo_encabezado = ParagraphStyle(
        'ReporteTablaEncabezado',
        parent=styles['BodyText'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=10,
        alignment=1,
        textColor=colors.white,
        wordWrap='CJK',
        splitLongWords=1,
    )
    estilo_celda = ParagraphStyle(
        'ReporteTablaCelda',
        parent=styles['BodyText'],
        fontName='Helvetica',
        fontSize=8,
        leading=10,
        wordWrap='CJK',
        splitLongWords=1,
    )

    def celda(valor, estilo):
        return Paragraph(escape('' if valor is None else str(valor)), estilo)

    data = [[celda(valor, estilo_encabezado) for valor in encabezados]]
    data.extend([[celda(valor, estilo_celda) for valor in fila] for fila in filas])
    return Table(data, colWidths=anchos, repeatRows=1)


def hora_generacion_reporte():
    return timezone.localtime().strftime('%H:%M')


def ensure_default_aulas():
    aulas_default = {
        'Pollitos': '1 año',
        'Jirafitas': '2 a 3 años',
        'Abejitas': '2 a 3 años',
    }
    for nombre, descripcion in aulas_default.items():
        aula, created = Aula.objects.get_or_create(
            nombre=nombre,
            defaults={'capacidad': 12, 'descripcion': descripcion}
        )
        if not created and aula.descripcion != descripcion:
            aula.descripcion = descripcion
            aula.save()


def validar_datos_apoderados(datos, permitir_alias_primer_apoderado=False):
    campos = ('nombres', 'parentesco', 'documento', 'telefono', 'correo', 'direccion')
    entradas = []
    errores = []

    for index in (1, 2, 3):
        apoderado = {
            campo: datos.get(f'apoderado_{index}_{campo}', '').strip()
            for campo in campos
        }

        if index == 1 and permitir_alias_primer_apoderado and not any(apoderado.values()):
            apoderado = {
                campo: datos.get(f'apoderado_{campo}', '').strip()
                for campo in campos
            }

        if index == 3 and not any(apoderado.values()):
            continue

        faltantes = [campo for campo in campos if not apoderado[campo]]
        if faltantes:
            errores.append(f'Completa todos los campos del apoderado {index}.')
            continue

        if apoderado['parentesco'] not in dict(Apoderado.PARENTESCOS):
            errores.append(f'Selecciona un parentesco válido para el apoderado {index}.')
        if not re.fullmatch(r'[0-9]{8}', apoderado['documento']):
            errores.append(f'El DNI del apoderado {index} debe contener exactamente 8 dígitos numéricos.')
        if not re.fullmatch(r'[0-9]{9}', apoderado['telefono']):
            errores.append(f'El teléfono del apoderado {index} debe contener exactamente 9 dígitos numéricos.')
        try:
            validate_email(apoderado['correo'])
        except ValidationError:
            errores.append(f'Ingresa un correo válido para el apoderado {index}.')

        entradas.append(apoderado)

    return entradas, errores


def fecha_nacimiento_invalida(valor):
    try:
        fecha = date.fromisoformat(valor)
    except (TypeError, ValueError):
        return True
    return fecha > timezone.localdate()


def telefono_usuario_invalido(valor):
    return not re.fullmatch(r'[0-9]{9}', valor)


def es_administrador(user):
    return user.is_authenticated and (user.is_superuser or getattr(user, 'rol', '') == 'admin')


def es_cuidadora(user):
    return user.is_authenticated and getattr(user, 'rol', '') == 'cuidadora'


def ninos_accesibles_por_usuario(user, queryset=None):
    if queryset is None:
        queryset = Nino.objects.filter(estado_matricula=True)

    if es_administrador(user):
        return queryset
    if not es_cuidadora(user):
        return queryset.none()
    if user.aula_id is None:
        return queryset.none()
    return queryset.filter(aula_id=user.aula_id)


def admin_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('login')
        if not es_administrador(request.user):
            messages.error(request, 'No tienes permisos de administrador para acceder a esta sección.')
            if es_cuidadora(request.user):
                return redirect('asistencia_hoy')
            return redirect('dashboard')
        return view_func(request, *args, **kwargs)
    return _wrapped


def cuidadora_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('login')
        if not (es_administrador(request.user) or es_cuidadora(request.user)):
            messages.error(request, 'No tienes permisos para acceder a esta sección.')
            return redirect('dashboard')
        return view_func(request, *args, **kwargs)
    return _wrapped


def login_view(request):
    if request.user.is_authenticated:
        return redirect('dashboard')
    
    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')
        user = authenticate(request, username=username, password=password)
        
        if user is not None:
            login(request, user)
            messages.success(request, f'¡Bienvenido {user.username}!')
            return redirect('dashboard')
        else:
            messages.error(request, 'Usuario o contraseña incorrectos')
    
    return render(request, 'core/login.html')


def registro_admin(request):
    if request.user.is_authenticated:
        return redirect('dashboard')

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        email = request.POST.get('email', '').strip()
        password = request.POST.get('password', '').strip()

        if not username or not password:
            messages.error(request, 'El usuario y la contraseña son obligatorios para registrar un administrador.')
            return redirect('login')

        if len(password) < 8:
            messages.error(request, 'La contraseña debe tener al menos 8 caracteres.')
            return redirect('login')

        if Usuario.objects.filter(username=username).exists():
            messages.error(request, 'Ya existe un usuario con ese nombre.')
            return redirect('login')

        if Usuario.objects.filter(rol='admin').exists():
            messages.error(request, 'Ya existe un administrador registrado. Inicia sesión para continuar.')
            return redirect('login')

        user = Usuario.objects.create_user(
            username=username,
            email=email,
            password=password,
            rol='admin',
            is_staff=True,
            is_superuser=True,
        )
        user.estado = True
        user.save()

        messages.success(request, 'Administrador registrado correctamente. Ya puedes iniciar sesión.')
        return redirect('login')

    return render(request, 'core/registro_admin.html')

def logout_view(request):
    logout(request)
    messages.info(request, 'Sesión cerrada correctamente')
    return redirect('login')

@login_required
def dashboard(request):
    if es_cuidadora(request.user) and not es_administrador(request.user):
        return redirect('asistencia_hoy')

    ensure_default_aulas()
    hoy = timezone.now().date()

    if es_administrador(request.user):
        ninos_disponibles = Nino.objects.filter(estado_matricula=True).select_related('aula')
        aulas_base = Aula.objects.order_by('nombre')
        total_ninos = ninos_disponibles.count()
        presentes = Asistencia.objects.filter(fecha=hoy, estado__in=['presente', 'tardanza']).count()
        ausentes = Asistencia.objects.filter(fecha=hoy, estado='ausente').count()
        incidencias_hoy = Incidencia.objects.filter(fecha=hoy).count()
        bitacoras_hoy = Bitacora.objects.filter(fecha=hoy).count()
    elif es_cuidadora(request.user):
        if request.user.aula_id is None:
            ninos_disponibles = Nino.objects.none()
            aulas_base = Aula.objects.none()
            total_ninos = 0
            presentes = 0
            ausentes = 0
            incidencias_hoy = 0
            bitacoras_hoy = 0
        else:
            ninos_disponibles = ninos_accesibles_por_usuario(
                request.user,
                Nino.objects.filter(estado_matricula=True).select_related('aula')
            )
            aulas_base = Aula.objects.filter(pk=request.user.aula_id)
            total_ninos = ninos_disponibles.count()
            presentes = Asistencia.objects.filter(
                fecha=hoy,
                estado__in=['presente', 'tardanza'],
                nino__aula_id=request.user.aula_id,
            ).count()
            ausentes = Asistencia.objects.filter(
                fecha=hoy,
                estado='ausente',
                nino__aula_id=request.user.aula_id,
            ).count()
            incidencias_hoy = Incidencia.objects.filter(
                fecha=hoy,
                nino__aula_id=request.user.aula_id,
            ).count()
            bitacoras_hoy = Bitacora.objects.filter(
                fecha=hoy,
                nino__aula_id=request.user.aula_id,
            ).count()
    else:
        ninos_disponibles = Nino.objects.none()
        aulas_base = Aula.objects.none()
        total_ninos = 0
        presentes = 0
        ausentes = 0
        incidencias_hoy = 0
        bitacoras_hoy = 0

    grupos_salones = []
    grupos_por_aula = {}
    for aula in aulas_base:
        grupo = {
            'id': f'aula-{aula.id}',
            'nombre': aula.nombre,
            'total_ninos': 0,
            'ninos': [],
            'presentes': [],
            'ausentes': [],
            'incidencias': [],
        }
        grupos_salones.append(grupo)
        grupos_por_aula[aula.id] = grupo

    ninos_activos = ninos_disponibles.order_by('apellidos', 'nombres')
    for nino in ninos_activos:
        grupo = grupos_por_aula.get(nino.aula_id)
        if grupo is None:
            grupo = grupos_por_aula.setdefault(None, {
                'id': 'sin-aula',
                'nombre': 'Sin salón asignado',
                'total_ninos': 0,
                'ninos': [],
                'presentes': [],
                'ausentes': [],
                'incidencias': [],
            })
            if grupo not in grupos_salones:
                grupos_salones.append(grupo)
        grupo['total_ninos'] += 1
        grupo['ninos'].append(nino)

    asistencias_hoy = Asistencia.objects.filter(fecha=hoy).select_related('nino', 'nino__aula').order_by('nino__apellidos', 'nino__nombres')
    if not es_administrador(request.user) and es_cuidadora(request.user) and request.user.aula_id is not None:
        asistencias_hoy = asistencias_hoy.filter(nino__aula_id=request.user.aula_id)
    for asistencia in asistencias_hoy:
        grupo = grupos_por_aula.get(asistencia.nino.aula_id)
        if grupo is None:
            continue
        detalle = {'nino': asistencia.nino, 'asistencia': asistencia}
        if asistencia.estado == 'ausente':
            grupo['ausentes'].append(detalle)
        elif asistencia.estado in ['presente', 'tardanza']:
            grupo['presentes'].append(detalle)

    incidencias_del_dia = Incidencia.objects.filter(fecha=hoy).select_related(
        'nino', 'nino__aula'
    ).order_by('hora')
    if not es_administrador(request.user) and es_cuidadora(request.user) and request.user.aula_id is not None:
        incidencias_del_dia = incidencias_del_dia.filter(nino__aula_id=request.user.aula_id)
    for incidencia in incidencias_del_dia:
        grupo = grupos_por_aula.get(incidencia.nino.aula_id)
        if grupo is None:
            grupo = grupos_por_aula.setdefault(None, {
                'id': 'sin-aula',
                'nombre': 'Sin salón asignado',
                'total_ninos': 0,
                'ninos': [],
                'presentes': [],
                'ausentes': [],
                'incidencias': [],
            })
            if grupo not in grupos_salones:
                grupos_salones.append(grupo)
        grupo['incidencias'].append(incidencia)

    asistencia_semanal = []
    for i in range(7):
        fecha = hoy - timedelta(days=i)
        total = Asistencia.objects.filter(fecha=fecha).count()
        presentes_dia = Asistencia.objects.filter(fecha=fecha, estado='presente').count()
        asistencia_semanal.append({
            'fecha': fecha.strftime('%d/%m'),
            'presentes': presentes_dia,
            'total': total
        })
    asistencia_semanal.reverse()

    horario_atencion = {
        'dias': 'Lunes a viernes',
        'inicio': '8:00 a. m.',
        'fin': '1:00 p. m.',
    }

    context = {
        'total_ninos': total_ninos,
        'presentes': presentes,
        'ausentes': ausentes,
        'incidencias_hoy': incidencias_hoy,
        'grupos_salones': grupos_salones,
        'bitacoras_hoy': bitacoras_hoy,
        'asistencia_semanal': asistencia_semanal,
        'hoy': hoy,
        'horario_atencion': horario_atencion,
    }
    return render(request, 'core/dashboard.html', context)


@login_required
@cuidadora_required
def entrega_segura(request):
    hoy = timezone.localdate()
    entregas_hoy = RegistroEntrega.objects.filter(fecha=hoy).select_related(
        'nino', 'apoderado', 'persona_entrega'
    )
    ninos_para_entrega = ninos_accesibles_por_usuario(
        request.user,
        Nino.objects.filter(
            estado_matricula=True,
            asistencia__fecha=hoy,
            asistencia__estado__in=['presente', 'tardanza'],
        ).select_related('aula').prefetch_related(
            'apoderados', 'autorizados'
        ).distinct(),
    ).order_by('apellidos', 'nombres')
    entregas_por_nino = {entrega.nino_id: entrega for entrega in entregas_hoy}
    for nino in ninos_para_entrega:
        nino.entrega_hoy = entregas_por_nino.get(nino.id)
        nino.responsables_entrega = [
            {
                'tipo': 'apoderado',
                'id': apoderado.id,
                'nombres': apoderado.nombres,
                'parentesco': apoderado.get_parentesco_display(),
                'documento': apoderado.documento,
                'dni_valido': bool(re.fullmatch(r'[0-9]{8}', apoderado.documento)),
            }
            for apoderado in nino.apoderados.all()
            if apoderado.estado
        ] + [
            {
                'tipo': 'autorizado',
                'id': autorizado.id,
                'nombres': autorizado.nombres,
                'parentesco': autorizado.parentesco,
                'documento': autorizado.documento,
                'dni_valido': bool(re.fullmatch(r'[0-9]{8}', autorizado.documento)),
            }
            for autorizado in nino.autorizados.all()
            if autorizado.estado
        ]

    return render(request, 'core/entrega_segura.html', {
        'ninos_para_entrega': ninos_para_entrega,
        'puede_registrar_entrega': es_administrador(request.user) or es_cuidadora(request.user),
    })


@login_required
@cuidadora_required
def registrar_entrega(request, nino_id):
    nino = get_object_or_404(
        ninos_accesibles_por_usuario(
            request.user,
            Nino.objects.filter(estado_matricula=True),
        ),
        id=nino_id,
    )
    hoy = timezone.localdate()

    if request.method == 'POST':
        if RegistroEntrega.objects.filter(nino=nino, fecha=hoy).exists():
            messages.error(request, f'{nino.nombre_completo} ya fue entregado hoy')
            return redirect('entrega_segura')

        asistencia = Asistencia.objects.filter(
            nino=nino, fecha=hoy, estado__in=['presente', 'tardanza']
        ).first()
        if not asistencia:
            messages.error(request, 'No se puede entregar un niño sin asistencia registrada hoy')
            return redirect('entrega_segura')

        accion = request.POST.get('accion', '')
        tipo_responsable = request.POST.get('responsable_tipo', '')
        responsable_id = request.POST.get('responsable_id', '').strip()

        if accion == 'no_coincide':
            messages.error(request, 'El DNI no coincide. No se autorizó la entrega.')
            return redirect('entrega_segura')

        if accion != 'aceptar' or not responsable_id.isdecimal():
            messages.error(request, 'Selecciona un responsable registrado para autorizar la entrega.')
            return redirect('entrega_segura')

        apoderado = None
        autorizado = None
        if tipo_responsable == 'apoderado':
            apoderado = Apoderado.objects.filter(
                pk=responsable_id,
                nino=nino,
                estado=True,
            ).first()
            persona = apoderado
        elif tipo_responsable == 'autorizado':
            autorizado = PersonaAutorizada.objects.filter(
                pk=responsable_id,
                nino=nino,
                estado=True,
            ).first()
            persona = autorizado
        else:
            persona = None

        if persona is None:
            messages.error(request, 'El responsable seleccionado no está autorizado para este niño.')
            return redirect('entrega_segura')

        if not re.fullmatch(r'[0-9]{8}', persona.documento):
            messages.error(request, 'El responsable no tiene un DNI válido registrado; no se puede autorizar la entrega.')
            return redirect('entrega_segura')

        with transaction.atomic():
            RegistroEntrega.objects.create(
                nino=nino,
                apoderado=apoderado,
                persona_entrega=autorizado,
                nombre_persona=persona.nombres,
                documento_verificado=persona.documento,
                usuario_verifica=request.user,
                observaciones=f'Parentesco: {persona.parentesco}',
            )
            if not asistencia.fecha_hora_salida and not asistencia.hora_salida:
                marca_salida = timezone.localtime()
                asistencia.hora_salida = marca_salida.time()
                asistencia.fecha_hora_salida = marca_salida
                asistencia.save(update_fields=['hora_salida', 'fecha_hora_salida'])

        messages.success(request, f'Entrega de {nino.nombre_completo} finalizada con éxito')

    return redirect('entrega_segura')

@login_required
@admin_required
def lista_ninos(request):
    puede_gestionar_estado = es_administrador(request.user)
    mostrar_inactivos = (
        puede_gestionar_estado and request.GET.get('estado') == 'inactivos'
    )
    ninos = ninos_accesibles_por_usuario(
        request.user,
        Nino.objects.filter(estado_matricula=not mostrar_inactivos),
    ).order_by('apellidos', 'nombres')
    return render(
        request,
        'core/ninos/lista.html',
        {
            'ninos': ninos,
            'puede_gestionar_estado': puede_gestionar_estado,
            'mostrar_inactivos': mostrar_inactivos,
        },
    )


@login_required
@admin_required
def lista_pagos(request):
    aulas = list(Aula.objects.order_by('nombre'))
    aula_seleccionada = request.GET.get('aula', '').strip()
    hoy = timezone.localdate()
    periodo = request.GET.get('periodo', '').strip()
    if not periodo and ('mes' in request.GET or 'anio' in request.GET):
        try:
            mes = int(request.GET.get('mes', ''))
            anio = int(request.GET.get('anio', ''))
            if anio > hoy.year:
                raise ValueError
            date(anio, mes, 1)
            periodo = f'{anio:04d}-{mes:02d}'
        except (TypeError, ValueError):
            messages.error(request, 'Selecciona un mes y un año válidos. No se permiten años posteriores al actual.')

    if periodo:
        try:
            fecha_periodo = date.fromisoformat(f'{periodo}-01')
            if fecha_periodo.strftime('%Y-%m') != periodo or fecha_periodo.year > hoy.year:
                raise ValueError
        except ValueError:
            messages.error(request, 'Selecciona un mes y año válidos. No se permiten años posteriores al actual.')
            periodo = ''
    if not periodo:
        periodo = hoy.strftime('%Y-%m')

    anio_seleccionado, mes_seleccionado = map(int, periodo.split('-'))
    dias_del_mes = calendar.monthrange(anio_seleccionado, mes_seleccionado)[1]
    try:
        dia_seleccionado = int(request.GET.get('dia', ''))
        if not 1 <= dia_seleccionado <= dias_del_mes:
            raise ValueError
    except ValueError:
        dia_seleccionado = (
            min(hoy.day, dias_del_mes)
            if periodo == hoy.strftime('%Y-%m')
            else dias_del_mes
        )
        if 'dia' in request.GET:
            messages.error(request, 'Selecciona un día válido para el mes elegido.')
    ninos = Nino.objects.filter(estado_matricula=True)

    if aula_seleccionada == 'sin-aula':
        ninos = ninos.filter(aula__isnull=True)
    elif aula_seleccionada in {str(aula.pk) for aula in aulas}:
        ninos = ninos.filter(aula_id=int(aula_seleccionada))
    else:
        aula_seleccionada = ''

    ninos = ninos.select_related('aula').prefetch_related(
        Prefetch(
            'pago_set',
            queryset=Pago.objects.filter(periodo=periodo).order_by('-pk'),
            to_attr='pagos_del_mes',
        )
    ).order_by('apellidos', 'nombres')

    for nino in ninos:
        nino.pago_del_mes = nino.pagos_del_mes[0] if nino.pagos_del_mes else None
        nino.esta_al_dia = bool(
            nino.pago_del_mes
            and nino.pago_del_mes.estado == 'pagado'
        )

    return render(
        request,
        'core/pagos/lista.html',
        {
            'ninos': ninos,
            'aulas': aulas,
            'aula_seleccionada': aula_seleccionada,
            'periodo': periodo,
            'dia_seleccionado': dia_seleccionado,
            'dias': range(1, dias_del_mes + 1),
            'anio_actual': hoy.year,
            'meses': [
                (1, 'Enero'), (2, 'Febrero'), (3, 'Marzo'), (4, 'Abril'),
                (5, 'Mayo'), (6, 'Junio'), (7, 'Julio'), (8, 'Agosto'),
                (9, 'Septiembre'), (10, 'Octubre'), (11, 'Noviembre'),
                (12, 'Diciembre'),
            ],
            'mes_seleccionado': mes_seleccionado,
            'anio_seleccionado': anio_seleccionado,
        },
    )


@login_required
@admin_required
def cambiar_estado_pago(request, nino_id):
    if request.method != 'POST':
        return redirect('lista_pagos')

    nino = get_object_or_404(Nino, pk=nino_id, estado_matricula=True)
    periodo = request.POST.get('periodo', '').strip()
    dia = request.POST.get('dia', '').strip()
    estado = request.POST.get('estado', '')
    aula = request.POST.get('aula', '').strip()
    fecha_pago_texto = request.POST.get('fecha_pago', '').strip()
    fecha_inicio_texto = request.POST.get('fecha_inicio', '').strip()
    fecha_termino_texto = request.POST.get('fecha_termino', '').strip()

    try:
        fecha_periodo = date.fromisoformat(f'{periodo}-01')
        if fecha_periodo.strftime('%Y-%m') != periodo or fecha_periodo.year > timezone.localdate().year:
            raise ValueError
        fecha_corte = date(fecha_periodo.year, fecha_periodo.month, int(dia))
    except ValueError:
        messages.error(request, 'Selecciona una fecha válida. No se permiten años posteriores al actual.')
        return redirect('lista_pagos')

    if estado not in {'pagado', 'pendiente'}:
        messages.error(request, 'Selecciona un estado de pago válido.')
        return redirect('lista_pagos')

    try:
        fecha_pago = date.fromisoformat(fecha_pago_texto) if fecha_pago_texto else None
        fecha_inicio = date.fromisoformat(fecha_inicio_texto) if fecha_inicio_texto else None
        fecha_termino = date.fromisoformat(fecha_termino_texto) if fecha_termino_texto else None
        if any(
            fecha is not None and fecha.isoformat() != fecha_texto
            for fecha, fecha_texto in (
                (fecha_pago, fecha_pago_texto),
                (fecha_inicio, fecha_inicio_texto),
                (fecha_termino, fecha_termino_texto),
            )
        ):
            raise ValueError
    except ValueError:
        messages.error(request, 'Ingresa fechas válidas para el pago y su período.')
        return redirect('lista_pagos')

    if bool(fecha_inicio) != bool(fecha_termino):
        messages.error(request, 'Ingresa tanto la fecha de inicio como la fecha de término del período.')
        return redirect('lista_pagos')
    if fecha_inicio and fecha_termino and fecha_inicio > fecha_termino:
        messages.error(request, 'La fecha de inicio no puede ser posterior a la fecha de término.')
        return redirect('lista_pagos')
    if estado == 'pagado':
        if not fecha_pago:
            messages.error(request, 'Ingresa manualmente la fecha en que se realizó el pago.')
            return redirect('lista_pagos')
        if not fecha_inicio or not fecha_termino:
            messages.error(request, 'Ingresa las fechas de inicio y término del período pagado.')
            return redirect('lista_pagos')

    pago = Pago.objects.filter(nino=nino, periodo=periodo).order_by('-pk').first()
    if pago:
        pago.estado = estado
        pago.fecha_pago = fecha_pago if estado == 'pagado' else None
        pago.fecha_inicio = fecha_inicio
        pago.fecha_termino = fecha_termino
        pago.save(update_fields=['estado', 'fecha_pago', 'fecha_inicio', 'fecha_termino'])
    else:
        Pago.objects.create(
            nino=nino,
            concepto='Mensualidad',
            periodo=periodo,
            monto=0,
            estado=estado,
            fecha_pago=fecha_pago if estado == 'pagado' else None,
            fecha_inicio=fecha_inicio,
            fecha_termino=fecha_termino,
        )

    estado_mensaje = 'al día' if estado == 'pagado' else 'con deuda'
    messages.success(request, f'Pago de {nino.nombre_completo} actualizado: {estado_mensaje}.')

    filtros = {'periodo': periodo}
    filtros['dia'] = fecha_corte.day
    if aula:
        filtros['aula'] = aula
    return redirect(f'{reverse("lista_pagos")}?{urlencode(filtros)}')


@login_required
@admin_required
def cambiar_estado_nino(request, nino_id):
    if request.method != 'POST':
        return redirect('lista_ninos')

    nino = get_object_or_404(Nino, id=nino_id)
    nino.estado_matricula = not nino.estado_matricula
    nino.save(update_fields=['estado_matricula'])
    estado = 'activado' if nino.estado_matricula else 'desactivado'
    messages.success(request, f'La matrícula de {nino.nombre_completo} fue {estado}.')
    return redirect('lista_ninos')

@login_required
@admin_required
def registrar_nino(request):
    ensure_default_aulas()
    aulas = Aula.objects.all()
    contexto = {'aulas': aulas, 'fecha_maxima': timezone.localdate().isoformat(), 'fecha_minima': fecha_minima_nacimiento().isoformat()}
    if request.method == 'POST':
        nombres = request.POST.get('nombres', '').strip()
        apellidos = request.POST.get('apellidos', '').strip()
        fecha_nacimiento = request.POST.get('fecha_nacimiento', '').strip()
        sexo = request.POST.get('sexo', '').strip()
        aula_id = request.POST.get('aula', '').strip()
        alergias = request.POST.get('alergias', '').strip()
        restricciones = request.POST.get('restricciones', '').strip()
        informacion_medica = request.POST.get('informacion_medica', '').strip()
        foto = request.FILES.get('foto')

        errores = []
        if fecha_nacimiento and fecha_nacimiento_invalida(fecha_nacimiento):
            errores.append('La fecha de nacimiento no puede ser posterior a la fecha actual.')
        edad = edad_desde_fecha_nacimiento(fecha_nacimiento)
        if edad is not None and edad > 5:
            errores.append('La edad del niño no puede superar los 5 años.')
        if sexo and sexo not in dict(Nino.SEXOS):
            errores.append('Selecciona un sexo válido.')
        aula = aulas.filter(pk=aula_id).first() if aula_id else None
        if aula_id and not aula:
            errores.append('Selecciona un aula válida.')

        if foto:
            try:
                validar_foto_jpg(foto)
            except ValidationError as error:
                errores.extend(error.messages)

        apoderado_entries, errores_apoderados = validar_datos_apoderados(
            request.POST,
            permitir_alias_primer_apoderado=True,
        )
        errores.extend(errores_apoderados)

        if errores:
            for error in errores:
                messages.error(request, error)
            return render(request, 'core/ninos/registrar.html', contexto)

        with transaction.atomic():
            nino = Nino.objects.create(
                nombres=nombres,
                apellidos=apellidos,
                fecha_nacimiento=date.fromisoformat(fecha_nacimiento) if fecha_nacimiento else None,
                sexo=sexo,
                aula=aula,
                alergias=alergias,
                restricciones=restricciones,
                informacion_medica=informacion_medica,
                foto=foto,
            )
            Pago.objects.create(
                nino=nino,
                concepto='Mensualidad',
                periodo=timezone.localdate().strftime('%Y-%m'),
                monto=0,
                estado='pendiente',
            )
            for apoderado_data in apoderado_entries:
                Apoderado.objects.create(nino=nino, **apoderado_data)

        messages.success(request, f'¡Niño {nino.nombre_completo} registrado exitosamente!')
        return redirect('lista_ninos')

    return render(
        request,
        'core/ninos/registrar.html',
        contexto,
    )


@login_required
@admin_required
@require_POST
def imprimir_ficha_inscripcion(request):
    def campo(etiqueta, valor):
        contenido = escape(valor.strip()) if valor else '________________'
        return Paragraph(f'<b>{etiqueta}:</b> {contenido}', estilo_campo)

    nino = {
        'nombres': request.POST.get('nombres', '').strip(),
        'apellidos': request.POST.get('apellidos', '').strip(),
        'fecha_nacimiento': request.POST.get('fecha_nacimiento', '').strip(),
    }
    apoderados = [
        {
            campo: request.POST.get(f'apoderado_{indice}_{campo}', '').strip()
            for campo in ('nombres', 'documento', 'telefono', 'direccion')
        }
        for indice in (1, 2)
    ]

    try:
        fecha_nacimiento = date.fromisoformat(nino['fecha_nacimiento'])
        fecha_nacimiento_texto = fecha_nacimiento.strftime('%d/%m/%Y')
    except ValueError:
        fecha_nacimiento_texto = '________________'
    edad = edad_desde_fecha_nacimiento(nino['fecha_nacimiento'])

    foto = request.FILES.get('foto')
    foto_contenido = None
    if foto:
        try:
            validar_foto_jpg(foto)
        except ValidationError as error:
            return HttpResponse(
                'No se pudo incluir la foto: ' + ' '.join(error.messages),
                status=400,
                content_type='text/plain; charset=utf-8',
            )
        foto.seek(0)
        foto_contenido = BytesIO(foto.read())

    buffer = BytesIO()
    ancho_util = A4[0] - 80
    estilos = getSampleStyleSheet()
    estilo_titulo = ParagraphStyle(
        'FichaInscripcionTitulo',
        parent=estilos['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=15,
        alignment=1,
        textColor=colors.HexColor('#24476B'),
        spaceAfter=12,
    )
    estilo_seccion = ParagraphStyle(
        'FichaInscripcionSeccion',
        parent=estilos['Heading2'],
        fontName='Helvetica-Bold',
        fontSize=11,
        textColor=colors.HexColor('#24476B'),
        spaceBefore=8,
        spaceAfter=5,
    )
    estilo_campo = ParagraphStyle(
        'FichaInscripcionCampo',
        parent=estilos['BodyText'],
        fontSize=9,
        leading=12,
    )
    estilo_acuerdo = ParagraphStyle(
        'FichaInscripcionAcuerdo',
        parent=estilos['BodyText'],
        fontSize=8.5,
        leading=10.5,
        spaceAfter=4,
    )
    logo = PDFImage(
        str(settings.BASE_DIR / 'static' / 'images' / 'logo-pecositos.png'),
        width=48,
        height=48,
        kind='proportional',
    )
    encabezado = Table(
        [[Paragraph('FICHA DE INSCRIPCIÓN PECOSITAS', estilo_titulo), logo]],
        colWidths=[ancho_util - 56, 56],
    )
    encabezado.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ALIGN', (1, 0), (1, 0), 'RIGHT'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))

    if foto_contenido:
        foto_flowable = PDFImage(
            foto_contenido,
            width=72,
            height=86,
            kind='proportional',
        )
    else:
        foto_flowable = Paragraph('FOTO', estilo_campo)

    detalle_alumno = Table(
        [
            [campo('NOMBRES', nino['nombres']), campo('DNI', '')],
            [
                campo('APELLIDOS', nino['apellidos']),
                campo('EDAD', f'{edad} años' if edad is not None else ''),
            ],
            [campo('F/N', fecha_nacimiento_texto), ''],
        ],
        colWidths=[(ancho_util - 96) * 0.68, (ancho_util - 96) * 0.32],
    )
    detalle_alumno.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]))
    datos_alumno = Table(
        [[foto_flowable, detalle_alumno]],
        colWidths=[96, ancho_util - 96],
    )
    datos_alumno.setStyle(TableStyle([
        ('BOX', (0, 0), (0, 0), 0.6, colors.HexColor('#8A9BAD')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ALIGN', (0, 0), (0, 0), 'CENTER'),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
    ]))

    primer_apoderado, segundo_apoderado = apoderados
    telefono = primer_apoderado['telefono'] or segundo_apoderado['telefono']
    direccion = primer_apoderado['direccion'] or segundo_apoderado['direccion']
    datos_familiares = Table(
        [
            [
                campo('MAMÁ / APODERADO 1', primer_apoderado['nombres']),
                campo('DNI', primer_apoderado['documento']),
            ],
            [
                campo('PAPÁ / APODERADO 2', segundo_apoderado['nombres']),
                campo('DNI', segundo_apoderado['documento']),
            ],
            [campo('TELÉFONO', telefono), campo('DIRECCIÓN', direccion)],
        ],
        colWidths=[ancho_util * 0.67, ancho_util * 0.33],
    )
    datos_familiares.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
    ]))

    declarante = primer_apoderado if primer_apoderado['nombres'] else segundo_apoderado
    acuerdos = [
        'Brindar información actualizada sobre los datos personales de mi niño/a y míos, tales como: dirección, teléfono, datos de personas autorizadas de mi niño/a o de la institución en caso de fuerza mayor, queda entendido que debo comunicar al personal directivo el retiro del menor con personas autorizadas.',
        'Informar a la maestra o auxiliar antes del ingreso del menor sobre alguna situación que requiera observación o mayor cuidado de mi menor hijo/a.',
        'Me comprometo a llevarlo y recogerlo diariamente en el horario establecido.',
        'Llevar una muda de ropa para el niño, que consiste en un pantalón o vestido, un polo y ropa interior, un par de medias o dos pañales desechables según sea el caso.',
        'Me comprometo a enviar la lonchera saludable.',
        'Debo pagar la mensualidad, entendiendo que en caso de enfermedad, viajes, traslados residenciales y cualquier falta no es causal de devolución del dinero.',
        'Tengo el compromiso de cancelar el material escolar, en los pagos que sean acordados con la dirección.',
        'Me comprometo a informar al personal directivo, o docentes de la guardería si mi hijo/a posee una condición médica que requiera farmacológico, para poder brindarle una atención adecuada, en cuanto a administración de medicamentos.',
        'Autorizo el uso de imagen de mi menor hijo en actividades en competencia de la institución para su publicación. (MARQUE)',
    ]
    elementos = [
        encabezado,
        Paragraph('DATOS DEL ALUMNO', estilo_seccion),
        datos_alumno,
        Spacer(1, 5),
        Paragraph('DATOS FAMILIARES', estilo_seccion),
        datos_familiares,
        Spacer(1, 6),
        Paragraph(
            f'YO {escape(declarante["nombres"].strip()) or "________________"}'
            f', Identificado con N° DNI {escape(declarante["documento"].strip()) or "________________"}, '
            'Declaro que la información suministrada es fidedigna así mismo me comprometo '
            'a cumplir con los siguientes acuerdos:',
            estilo_acuerdo,
        ),
    ]
    elementos.extend(
        Paragraph(f'{indice}. {escape(acuerdo)}', estilo_acuerdo)
        for indice, acuerdo in enumerate(acuerdos, start=1)
    )
    elementos.extend([
        Spacer(1, 4),
        Paragraph('<b>AUTORIZACIÓN DE USO DE IMAGEN:</b>', estilo_campo),
        Paragraph('SI (______) &nbsp;&nbsp;&nbsp; NO (______ )', estilo_campo),
        Spacer(1, 10),
        Paragraph('<b>FIRMA DE LA MADRE/PADRE:</b>', estilo_campo),
        Spacer(1, 28),
        Paragraph('____________________________________________', estilo_campo),
    ])

    documento = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=40,
        leftMargin=40,
        topMargin=30,
        bottomMargin=30,
        title='Ficha de inscripción Pecositas',
    )
    documento.build(elementos)

    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = 'inline; filename="ficha_inscripcion.pdf"'
    response['Cache-Control'] = 'private, no-store'
    return response


@login_required
@admin_required
def detalle_nino(request, nino_id):
    nino = get_object_or_404(
        ninos_accesibles_por_usuario(request.user, Nino.objects.filter(pk=nino_id)),
        pk=nino_id,
    )
    return render(
        request,
        'core/ninos/detalle.html',
        {
            'nino': nino,
            'nino_id': nino.id,
            'puede_editar_nino': es_administrador(request.user),
        },
    )

@login_required
@admin_required
def editar_nino(request, nino_id):
    ensure_default_aulas()
    nino = get_object_or_404(Nino, id=nino_id)
    apoderados = list(nino.apoderados.order_by('id')[:3])
    
    if request.method == 'POST':
        foto = request.FILES.get('foto')
        if foto:
            try:
                validar_foto_jpg(foto)
            except ValidationError as error:
                messages.error(request, error.messages[0])
                return render(
                    request,
                    'core/ninos/editar.html',
                    {
                        'nino': nino,
                        'aulas': Aula.objects.all(),
                        'apoderados': apoderados,
                        'fecha_maxima': timezone.localdate().isoformat(),
                    },
                )

        fecha_nacimiento = request.POST.get('fecha_nacimiento', '')
        if fecha_nacimiento_invalida(fecha_nacimiento):
            messages.error(request, 'La fecha de nacimiento no puede ser posterior a la fecha actual.')
            aulas = Aula.objects.all()
            return render(
                request,
                'core/ninos/editar.html',
                {
                    'nino': nino,
                    'aulas': aulas,
                    'apoderados': apoderados,
                    'fecha_maxima': timezone.localdate().isoformat(),
                    'fecha_minima': fecha_minima_nacimiento().isoformat(),
                },
            )

        edad = edad_desde_fecha_nacimiento(fecha_nacimiento)
        if edad is not None and edad > 5:
            messages.error(request, 'La edad del niño no puede superar los 5 años.')
            return render(
                request,
                'core/ninos/editar.html',
                {
                    'nino': nino,
                    'aulas': Aula.objects.all(),
                    'apoderados': apoderados,
                    'fecha_maxima': timezone.localdate().isoformat(),
                    'fecha_minima': fecha_minima_nacimiento().isoformat(),
                },
            )

        _, errores_apoderados = validar_datos_apoderados(request.POST)
        if errores_apoderados:
            for error in errores_apoderados:
                messages.error(request, error)
            return render(
                request,
                'core/ninos/editar.html',
                {
                    'nino': nino,
                    'aulas': Aula.objects.all(),
                    'apoderados': apoderados,
                    'fecha_maxima': timezone.localdate().isoformat(),
                    'fecha_minima': fecha_minima_nacimiento().isoformat(),
                },
            )

        nino.nombres = request.POST.get('nombres', nino.nombres)
        nino.apellidos = request.POST.get('apellidos', nino.apellidos)
        nino.fecha_nacimiento = fecha_nacimiento
        nino.sexo = request.POST.get('sexo', nino.sexo)
        nino.alergias = request.POST.get('alergias', nino.alergias)
        nino.restricciones = request.POST.get('restricciones', nino.restricciones)
        nino.informacion_medica = request.POST.get('informacion_medica', nino.informacion_medica)
        
        if foto:
            nino.foto = foto
        
        aula_id = request.POST.get('aula')
        if aula_id:
            try:
                nino.aula = Aula.objects.get(id=aula_id)
            except Aula.DoesNotExist:
                pass

        for index in [1, 2, 3]:
            nombres = request.POST.get(f'apoderado_{index}_nombres', '').strip()
            parentesco = request.POST.get(f'apoderado_{index}_parentesco', '').strip()
            documento = request.POST.get(f'apoderado_{index}_documento', '').strip()
            telefono = request.POST.get(f'apoderado_{index}_telefono', '').strip()
            correo = request.POST.get(f'apoderado_{index}_correo', '').strip()
            direccion = request.POST.get(f'apoderado_{index}_direccion', '').strip()

            if not any([nombres, parentesco, documento, telefono, correo, direccion]):
                continue

            apoderado = apoderados[index - 1] if index - 1 < len(apoderados) else None
            if apoderado is None:
                apoderado = Apoderado(nino=nino)

            apoderado.nombres = nombres
            apoderado.parentesco = parentesco
            apoderado.documento = documento
            apoderado.telefono = telefono
            apoderado.correo = correo
            apoderado.direccion = direccion
            apoderado.estado = True
            apoderado.save()

        nino.save()
        messages.success(request, f'Niño {nino.nombre_completo} actualizado correctamente')
        return redirect('detalle_nino', nino_id=nino.id)
    
    aulas = Aula.objects.all()
    return render(
        request,
        'core/ninos/editar.html',
        {
            'nino': nino,
            'aulas': aulas,
            'apoderados': apoderados,
            'fecha_maxima': timezone.localdate().isoformat(),
            'fecha_minima': fecha_minima_nacimiento().isoformat(),
        },
    )

@login_required
@cuidadora_required
def asistencia_hoy(request):
    hoy = timezone.localdate()
    hora_actual = timezone.localtime().time()
    dentro_horario_ingreso = (
        HORA_INICIO_ASISTENCIA <= hora_actual < HORA_FIN_ASISTENCIA
    )
    es_admin = es_administrador(request.user)
    ninos = list(
        ninos_accesibles_por_usuario(
            request.user,
            Nino.objects.filter(estado_matricula=True).select_related('aula'),
        )
    )

    for nino in ninos:
        puede_registrar = es_admin or es_cuidadora(request.user)
        if puede_registrar:
            Asistencia.objects.get_or_create(
                nino=nino,
                fecha=hoy,
                defaults={'estado': 'ausente'},
            )

    nino_ids = {nino.id for nino in ninos}
    asistencias_existentes = Asistencia.objects.filter(fecha=hoy).select_related('nino', 'nino__aula')
    if not es_administrador(request.user):
        if request.user.aula_id is None:
            asistencias_existentes = asistencias_existentes.none()
        else:
            asistencias_existentes = asistencias_existentes.filter(
                nino__aula_id=request.user.aula_id
            )
    asistencias_existentes = list(asistencias_existentes)
    asistencias_por_nino = {
        asistencia.nino_id: asistencia for asistencia in asistencias_existentes
    }
    asistencias = []
    for nino in ninos:
        asistencia = asistencias_por_nino.get(nino.id)
        if asistencia is None:
            estado = (
                'ausente'
                if es_admin or es_cuidadora(request.user)
                else 'sin_registro'
            )
            asistencia = Asistencia(nino=nino, fecha=hoy, estado=estado)
        asistencia.puede_registrar_asistencia = es_admin or es_cuidadora(request.user)
        asistencia.puede_registrar_ingreso = (
            asistencia.puede_registrar_asistencia and dentro_horario_ingreso
        )
        asistencias.append(asistencia)
    for asistencia in asistencias_existentes:
        if asistencia.nino_id not in nino_ids:
            asistencia.puede_registrar_asistencia = es_admin or es_cuidadora(request.user)
            asistencia.puede_registrar_ingreso = (
                asistencia.puede_registrar_asistencia and dentro_horario_ingreso
            )
            asistencias.append(asistencia)

    context = {
        'asistencias': asistencias,
        'hoy': hoy,
        'total': len(ninos),
        'presentes': sum(asistencia.estado == 'presente' for asistencia in asistencias),
        'ausentes': sum(asistencia.estado == 'ausente' for asistencia in asistencias),
        'tardanzas': sum(asistencia.estado == 'tardanza' for asistencia in asistencias),
    }
    return render(request, 'core/asistencia/hoy.html', context)


def _asistencia_editable_por_usuario(request, asistencia_id):
    asistencias = Asistencia.objects.all()
    if not es_administrador(request.user):
        if request.user.aula_id is None:
            asistencias = asistencias.none()
        else:
            asistencias = asistencias.filter(
                fecha=timezone.localdate(),
                nino__aula_id=request.user.aula_id,
            )
    return get_object_or_404(asistencias, id=asistencia_id)


@login_required
@cuidadora_required
def registrar_asistencia(request, asistencia_id):
    asistencia = _asistencia_editable_por_usuario(request, asistencia_id)
    
    if request.method == 'POST':
        marca_ingreso = timezone.localtime()
        if not (
            HORA_INICIO_ASISTENCIA
            <= marca_ingreso.time()
            < HORA_FIN_ASISTENCIA
        ):
            messages.error(
                request,
                'El registro de asistencia solo está disponible entre las 8:00 a. m. y la 1:00 p. m.',
            )
            return redirect('asistencia_hoy')

        estado = request.POST.get('estado')
        if estado not in dict(Asistencia.ESTADOS):
            messages.error(request, 'Selecciona un estado de asistencia válido.')
            return redirect('asistencia_hoy')
        motivo = request.POST.get('motivo_ausencia', '')
        
        asistencia.estado = estado
        asistencia.motivo_ausencia = motivo
        asistencia.usuario_registro = request.user
        
        if estado != 'ausente' and not asistencia.fecha_hora_ingreso and not asistencia.hora_ingreso:
            asistencia.fecha = marca_ingreso.date()
            asistencia.hora_ingreso = marca_ingreso.time()
            asistencia.fecha_hora_ingreso = marca_ingreso
        
        asistencia.save()
        messages.success(request, f'Asistencia de {asistencia.nino.nombre_completo} actualizada')
    
    return redirect('asistencia_hoy')

@login_required
@cuidadora_required
def registrar_salida(request, asistencia_id):
    asistencia = _asistencia_editable_por_usuario(request, asistencia_id)
    
    if request.method == 'POST':
        if not asistencia.fecha_hora_ingreso and not asistencia.hora_ingreso:
            messages.error(request, 'Registre el ingreso antes de marcar la salida')
        elif asistencia.fecha_hora_salida or asistencia.hora_salida:
            messages.warning(request, f'La salida de {asistencia.nino.nombre_completo} ya fue registrada')
        else:
            marca_salida = timezone.localtime()
            asistencia.hora_salida = marca_salida.time()
            asistencia.fecha_hora_salida = marca_salida
            asistencia.save()
            messages.success(request, f'Salida de {asistencia.nino.nombre_completo} registrada correctamente')
    
    return redirect('asistencia_hoy')

@login_required
@cuidadora_required
def bitacora_hoy(request):
    hoy = timezone.localdate()
    limpiar_filtros = request.GET.get('limpiar') == '1'
    if limpiar_filtros:
        fecha_desde_parametro = ''
        fecha_hasta_parametro = ''
    elif 'fecha_desde' not in request.GET and 'fecha_hasta' not in request.GET:
        fecha_desde_parametro = hoy.isoformat()
        fecha_hasta_parametro = hoy.isoformat()
    else:
        fecha_desde_parametro = request.GET.get('fecha_desde', '').strip()
        fecha_hasta_parametro = request.GET.get('fecha_hasta', '').strip()

    try:
        fecha_desde = date.fromisoformat(fecha_desde_parametro) if fecha_desde_parametro else None
        fecha_hasta = date.fromisoformat(fecha_hasta_parametro) if fecha_hasta_parametro else None
    except ValueError:
        messages.error(request, 'El período seleccionado contiene una fecha no válida.')
        fecha_desde = hoy
        fecha_hasta = hoy
        fecha_desde_parametro = hoy.isoformat()
        fecha_hasta_parametro = hoy.isoformat()

    if fecha_desde and fecha_hasta and fecha_desde > fecha_hasta:
        messages.error(request, 'La fecha inicial no puede ser posterior a la fecha final.')
        fecha_desde = hoy
        fecha_hasta = hoy
        fecha_desde_parametro = hoy.isoformat()
        fecha_hasta_parametro = hoy.isoformat()

    incluye_hoy = (
        (fecha_desde is None or fecha_desde <= hoy)
        and (fecha_hasta is None or hoy <= fecha_hasta)
    )
    if incluye_hoy:
        ninos_activos = ninos_accesibles_por_usuario(
            request.user,
            Nino.objects.filter(estado_matricula=True),
        )
        for nino in ninos_activos:
            Bitacora.objects.get_or_create(nino=nino, fecha=hoy)

    bitacoras = Bitacora.objects.select_related('nino', 'nino__aula')
    if not es_administrador(request.user):
        ninos_visibles = ninos_accesibles_por_usuario(request.user, Nino.objects.all())
        bitacoras = bitacoras.filter(nino__in=ninos_visibles)
    if fecha_desde:
        bitacoras = bitacoras.filter(fecha__gte=fecha_desde)
    if fecha_hasta:
        bitacoras = bitacoras.filter(fecha__lte=fecha_hasta)

    nino_parametro = '' if limpiar_filtros else request.GET.get('nino', '').strip()
    if nino_parametro:
        if nino_parametro.isdigit():
            bitacoras = bitacoras.filter(nino_id=int(nino_parametro))
        else:
            messages.error(request, 'El filtro de niño no es válido.')
            nino_parametro = ''

    aula_parametro = '' if limpiar_filtros else request.GET.get('aula', '').strip()
    if aula_parametro:
        if aula_parametro.isdigit():
            bitacoras = bitacoras.filter(nino__aula_id=int(aula_parametro))
        else:
            messages.error(request, 'El filtro de aula no es válido.')
            aula_parametro = ''

    estado_animo_parametro = '' if limpiar_filtros else request.GET.get('estado_animo', '').strip()
    if estado_animo_parametro:
        estados_validos = dict(Bitacora.ESTADOS_ANIMO)
        if estado_animo_parametro in estados_validos:
            bitacoras = bitacoras.filter(estado_animo=estado_animo_parametro)
        else:
            messages.error(request, 'El filtro de estado de ánimo no es válido.')
            estado_animo_parametro = ''

    bitacoras = bitacoras.order_by('-fecha', 'nino__apellidos', 'nino__nombres')
    fechas_bitacoras = {bitacora.fecha for bitacora in bitacoras}
    menus_por_fecha = {}
    if fechas_bitacoras:
        menus_desayuno = MenuDiario.objects.filter(
            fecha__in=fechas_bitacoras,
            tipo_comida='desayuno',
        )
        for menu in menus_desayuno:
            menus_por_fecha.setdefault(menu.fecha, []).append(menu)
        for bitacora in bitacoras:
            bitacora.puede_gestionar = es_administrador(request.user) or es_cuidadora(request.user)
            bitacora.menus_desayuno = menus_por_fecha.get(bitacora.fecha, [])
            lineas_alimentacion = bitacora.alimentacion.splitlines()
            bitacora.desayunos_seleccionados = [
                opcion for opcion in OPCIONES_DESAYUNO if opcion in lineas_alimentacion
            ]
            bitacora.alimentacion_base = '\n'.join(
                linea for linea in lineas_alimentacion if linea not in OPCIONES_DESAYUNO
            )
            menu_actual = next(
                (
                    menu for menu in bitacora.menus_desayuno
                    if menu.descripcion == bitacora.alimentacion_base
                ),
                None,
            )
            bitacora.menu_desayuno_seleccionado_id = menu_actual.id if menu_actual else ''
            descansos_actuales = bitacora.descanso.splitlines()
            opciones_descanso = [
                {'valor': opcion, 'seleccionado': opcion in descansos_actuales}
                for opcion in OPCIONES_DESCANSO
            ]
            opciones_descanso.extend(
                {'valor': descanso, 'seleccionado': True}
                for descanso in descansos_actuales
                if descanso and descanso not in OPCIONES_DESCANSO
            )
            bitacora.opciones_descanso = opciones_descanso

    aulas = Aula.objects.order_by('nombre')
    if not es_administrador(request.user):
        aulas = aulas.filter(pk=request.user.aula_id)
    if not es_administrador(request.user):
        ninos = ninos_accesibles_por_usuario(
            request.user,
            Nino.objects.all(),
        ).order_by('apellidos', 'nombres')
    else:
        ninos = Nino.objects.all().order_by('apellidos', 'nombres')

    context = {
        'bitacoras': bitacoras,
        'hoy': hoy,
        'aulas': aulas,
        'ninos': ninos,
        'opciones_desayuno': OPCIONES_DESAYUNO,
        'estados_animo': Bitacora.ESTADOS_ANIMO,
        'filtros': {
            'fecha_desde': fecha_desde_parametro,
            'fecha_hasta': fecha_hasta_parametro,
            'nino': nino_parametro,
            'aula': aula_parametro,
            'estado_animo': estado_animo_parametro,
        },
    }
    return render(request, 'core/bitacora/hoy.html', context)

@login_required
@cuidadora_required
def registrar_bitacora(request, bitacora_id):
    bitacoras = Bitacora.objects.select_related('nino')
    if not es_administrador(request.user):
        ninos_visibles = ninos_accesibles_por_usuario(request.user, Nino.objects.all())
        bitacoras = bitacoras.filter(nino__in=ninos_visibles)
    bitacora = get_object_or_404(bitacoras, id=bitacora_id)
    
    if request.method == 'POST':
        menu_desayuno_id = request.POST.get('menu_desayuno', '').strip()
        if menu_desayuno_id:
            menu_desayuno = MenuDiario.objects.filter(
                id=menu_desayuno_id,
                fecha=bitacora.fecha,
                tipo_comida='desayuno',
            ).first()
            if menu_desayuno is None:
                messages.error(request, 'Selecciona un menú de desayuno válido para la fecha de esta bitácora.')
                return redirect('bitacora_hoy')
            alimentacion_base = menu_desayuno.descripcion
        else:
            alimentacion_base = '\n'.join(
                linea for linea in bitacora.alimentacion.splitlines() if linea not in OPCIONES_DESAYUNO
            )
        desayunos_seleccionados = request.POST.getlist('desayuno')
        if any(desayuno not in OPCIONES_DESAYUNO for desayuno in desayunos_seleccionados):
            messages.error(request, 'Selecciona únicamente las opciones disponibles para el desayuno.')
            return redirect('bitacora_hoy')
        bitacora.alimentacion = '\n'.join(
            [valor for valor in [alimentacion_base, *dict.fromkeys(desayunos_seleccionados)] if valor]
        )
        descansos_seleccionados = request.POST.getlist('descanso')
        descansos_actuales = bitacora.descanso.splitlines()
        opciones_validas = set(OPCIONES_DESCANSO + descansos_actuales)
        if any(descanso not in opciones_validas for descanso in descansos_seleccionados):
            messages.error(request, 'Selecciona únicamente las opciones disponibles para el descanso.')
            return redirect('bitacora_hoy')
        descanso_otro = request.POST.get('descanso_otro', '').strip()
        if request.POST.get('descanso_otro_activar') == 'on':
            if not descanso_otro or len(descanso_otro) > 500:
                messages.error(request, 'Escribe una opción de descanso de hasta 500 caracteres.')
                return redirect('bitacora_hoy')
            descansos_seleccionados.append(descanso_otro)
        bitacora.descanso = '\n'.join(dict.fromkeys(descansos_seleccionados))
        bitacora.actividades = request.POST.get('actividades', '')
        bitacora.higiene = request.POST.get('higiene', '')
        bitacora.estado_animo = request.POST.get('estado_animo', '')
        bitacora.observaciones = request.POST.get('observaciones', '')
        bitacora.usuario_registro = request.user
        bitacora.save()
        messages.success(request, f'Bitácora de {bitacora.nino.nombre_completo} actualizada')
    
    return redirect('bitacora_hoy')


@login_required
@admin_required
def menu_diario(request):
    fecha_parametro = request.GET.get('fecha', '')
    try:
        fecha = date.fromisoformat(fecha_parametro) if fecha_parametro else timezone.localdate()
    except ValueError:
        messages.error(request, 'La fecha seleccionada no es válida.')
        fecha = timezone.localdate()

    menus = MenuDiario.objects.filter(fecha=fecha)
    return render(
        request,
        'core/menu/diario.html',
        {
            'menus': menus,
            'fecha': fecha,
            'puede_gestionar_menu': es_administrador(request.user),
            'tipos_comida': MenuDiario.TIPOS_COMIDA,
        },
    )


@login_required
@admin_required
def crear_menu_diario(request):
    if request.method != 'POST':
        return redirect('menu_diario')

    fecha_texto = request.POST.get('fecha', '')
    tipo_comida = request.POST.get('tipo_comida', '')
    descripcion = request.POST.get('descripcion', '').strip()
    try:
        fecha = date.fromisoformat(fecha_texto)
    except ValueError:
        messages.error(request, 'Selecciona una fecha válida para el menú.')
        return redirect('menu_diario')

    if tipo_comida not in dict(MenuDiario.TIPOS_COMIDA) or not descripcion:
        messages.error(request, 'Selecciona el tipo de comida e ingresa su descripción.')
        return redirect(f'{reverse("menu_diario")}?fecha={fecha.isoformat()}')

    if MenuDiario.objects.filter(fecha=fecha, tipo_comida=tipo_comida).exists():
        messages.error(request, 'Ya existe un menú para ese tipo de comida y fecha. Puedes editarlo.')
        return redirect(f'{reverse("menu_diario")}?fecha={fecha.isoformat()}')

    MenuDiario.objects.create(
        fecha=fecha,
        tipo_comida=tipo_comida,
        descripcion=descripcion,
        usuario_registro=request.user,
    )
    messages.success(request, 'Menú guardado correctamente.')
    return redirect(f'{reverse("menu_diario")}?fecha={fecha.isoformat()}')


@login_required
@admin_required
def editar_menu_diario(request, menu_id):
    menu = get_object_or_404(MenuDiario, id=menu_id)
    if request.method == 'POST':
        fecha_texto = request.POST.get('fecha', '')
        tipo_comida = request.POST.get('tipo_comida', '')
        descripcion = request.POST.get('descripcion', '').strip()
        try:
            fecha = date.fromisoformat(fecha_texto)
        except ValueError:
            messages.error(request, 'Selecciona una fecha válida para el menú.')
            return redirect('editar_menu_diario', menu_id=menu.id)

        if tipo_comida not in dict(MenuDiario.TIPOS_COMIDA) or not descripcion:
            messages.error(request, 'Selecciona el tipo de comida e ingresa su descripción.')
        elif MenuDiario.objects.filter(
            fecha=fecha,
            tipo_comida=tipo_comida,
        ).exclude(id=menu.id).exists():
            messages.error(request, 'Ya existe un menú para ese tipo de comida y fecha.')
        else:
            menu.fecha = fecha
            menu.tipo_comida = tipo_comida
            menu.descripcion = descripcion
            menu.save(update_fields=['fecha', 'tipo_comida', 'descripcion'])
            messages.success(request, 'Menú actualizado correctamente.')
            return redirect(f'{reverse("menu_diario")}?fecha={fecha.isoformat()}')

    return render(
        request,
        'core/menu/editar.html',
        {'menu': menu, 'tipos_comida': MenuDiario.TIPOS_COMIDA},
    )


@login_required
@admin_required
def eliminar_menu_diario(request, menu_id):
    if request.method != 'POST':
        return redirect('menu_diario')

    menu = get_object_or_404(MenuDiario, id=menu_id)
    fecha = menu.fecha
    menu.delete()
    messages.success(request, 'Menú eliminado correctamente.')
    return redirect(f'{reverse("menu_diario")}?fecha={fecha.isoformat()}')


@login_required
@cuidadora_required
def lista_incidencias(request):
    incidencias = Incidencia.objects.select_related('nino', 'nino__aula').order_by('-fecha', '-hora')
    if not es_administrador(request.user):
        if request.user.aula_id is None:
            incidencias = incidencias.none()
        else:
            incidencias = incidencias.filter(nino__aula_id=request.user.aula_id)
    return render(
        request,
        'core/incidencias/lista.html',
        {
            'incidencias': incidencias,
            'puede_gestionar_incidencias': es_administrador(request.user),
            'puede_registrar_incidencia': es_administrador(request.user)
            or (es_cuidadora(request.user) and request.user.aula_id is not None),
        },
    )

@login_required
@cuidadora_required
def registrar_incidencia(request):
    ninos = Nino.objects.filter(estado_matricula=True)
    if not es_administrador(request.user):
        if request.user.aula_id is None:
            ninos = ninos.none()
        else:
            ninos = ninos.filter(aula_id=request.user.aula_id)

    if request.method == 'POST':
        nino_id = request.POST.get('nino')
        tipo = request.POST.get('tipo')
        descripcion = request.POST.get('descripcion')
        accion_realizada = request.POST.get('accion_realizada', '')
        comunicacion_apoderado = request.POST.get('comunicacion_apoderado') == 'on'
        
        if nino_id and tipo and descripcion:
            nino = get_object_or_404(ninos, id=nino_id)
            incidencia = Incidencia(
                nino=nino,
                tipo=tipo,
                descripcion=descripcion,
                accion_realizada=accion_realizada,
                comunicacion_apoderado=comunicacion_apoderado,
                usuario_registro=request.user
            )
            incidencia.save()
            messages.success(request, 'Incidencia registrada exitosamente')
            return redirect('lista_incidencias')
        else:
            messages.error(request, 'Por favor completa todos los campos obligatorios')
    
    return render(
        request,
        'core/incidencias/registrar.html',
        {
            'ninos': ninos,
            'puede_registrar_incidencia': es_administrador(request.user)
            or (es_cuidadora(request.user) and request.user.aula_id is not None),
        },
    )

@login_required
@cuidadora_required
def detalle_incidencia(request, incidencia_id):
    incidencia = get_object_or_404(Incidencia.objects.select_related('nino', 'nino__aula'), id=incidencia_id)
    if not es_administrador(request.user):
        if request.user.aula_id is None or incidencia.nino.aula_id != request.user.aula_id:
            messages.error(request, 'No puedes ver incidencias de otra aula.')
            return redirect('lista_incidencias')
    return render(
        request,
        'core/incidencias/detalle.html',
        {
            'incidencia': incidencia,
            'puede_gestionar_incidencias': es_administrador(request.user),
        },
    )

@login_required
@admin_required
def finalizar_incidencia(request, incidencia_id):
    incidencia = get_object_or_404(Incidencia, id=incidencia_id)

    if request.method == 'POST':
        incidencia.estado = 'cerrado'
        if not incidencia.accion_realizada:
            incidencia.accion_realizada = 'Acción finalizada' 
        incidencia.save()
        messages.success(request, f'Incidencia de {incidencia.nino.nombre_completo} finalizada correctamente')

    return redirect('lista_incidencias')

@login_required
@admin_required
def generar_reportes(request):
    hoy = timezone.localdate()
    return render(request, 'core/reportes/index.html', {
        'ninos_reporte': Nino.objects.filter(estado_matricula=True).order_by('apellidos', 'nombres'),
        'meses': [
            (1, 'Enero'), (2, 'Febrero'), (3, 'Marzo'), (4, 'Abril'),
            (5, 'Mayo'), (6, 'Junio'), (7, 'Julio'), (8, 'Agosto'),
            (9, 'Septiembre'), (10, 'Octubre'), (11, 'Noviembre'),
            (12, 'Diciembre'),
        ],
        'aulas_reporte': Aula.objects.order_by('nombre'),
        'hoy_reporte': hoy,
        'ruta_reportes': str(settings.REPORTS_ROOT),
    })


def rango_mensual_reporte(request):
    hoy = timezone.localdate()
    try:
        anio = int(request.GET.get('anio', hoy.year))
        mes = int(request.GET.get('mes', hoy.month))
        fecha_inicio = date(anio, mes, 1)
        if anio > hoy.year or fecha_inicio > hoy:
            raise ValueError
    except (TypeError, ValueError):
        messages.error(
            request,
            'Selecciona un mes y año válidos para el reporte. No se permiten meses futuros.',
        )
        return None

    fecha_fin = date(anio, mes, calendar.monthrange(anio, mes)[1])
    nombres_meses = (
        'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio',
        'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre',
    )
    etiqueta_mes = f'{nombres_meses[mes - 1].capitalize()} {anio}'
    return fecha_inicio, fecha_fin, f'{anio:04d}-{mes:02d}', etiqueta_mes


def filtrar_alumno_reporte(request, registros):
    alumno_id = request.GET.get('nino', '').strip()
    if not alumno_id:
        return registros, 'Todos los alumnos', None
    if not alumno_id.isdecimal():
        messages.error(request, 'Selecciona un alumno válido para el reporte.')
        return None

    try:
        alumno = Nino.objects.filter(pk=int(alumno_id)).first()
    except (OverflowError, ValueError):
        messages.error(request, 'Selecciona un alumno válido para el reporte.')
        return None
    if alumno is None:
        messages.error(request, 'El alumno seleccionado no existe.')
        return None
    return registros.filter(nino=alumno), alumno.nombre_completo, alumno.pk


@login_required
@admin_required
def reporte_pagos(request):
    hoy = timezone.localdate()
    rango = rango_mensual_reporte(request)
    if rango is None:
        return redirect('generar_reportes')
    _, fecha_fin, periodo, etiqueta_mes = rango
    fecha_corte = min(fecha_fin, hoy)

    estado_pago = request.GET.get('estado', '').strip()
    if estado_pago not in {'', 'al_dia', 'debe'}:
        messages.error(request, 'Selecciona un estado de pago válido para el reporte.')
        return redirect('generar_reportes')

    aula_id = request.GET.get('aula', '').strip()
    ninos = Nino.objects.filter(estado_matricula=True)
    aula_nombre = 'Todas las aulas'
    if aula_id:
        if not aula_id.isdecimal():
            messages.error(request, 'Selecciona un aula válida para el reporte de pagos.')
            return redirect('generar_reportes')
        aula = get_object_or_404(Aula, pk=int(aula_id))
        ninos = ninos.filter(aula=aula)
        aula_nombre = aula.nombre

    ninos = list(ninos.select_related('aula').prefetch_related(
        Prefetch(
            'pago_set',
            queryset=Pago.objects.filter(periodo=periodo).order_by('-pk'),
            to_attr='pagos_del_mes',
        )
    ).order_by('apellidos', 'nombres'))

    for nino in ninos:
        nino.pago_del_mes = nino.pagos_del_mes[0] if nino.pagos_del_mes else None
        nino.esta_al_dia = bool(
            nino.pago_del_mes
            and nino.pago_del_mes.estado == 'pagado'
        )
    if estado_pago == 'al_dia':
        ninos = [nino for nino in ninos if nino.esta_al_dia]
    elif estado_pago == 'debe':
        ninos = [nino for nino in ninos if not nino.esta_al_dia]

    styles = getSampleStyleSheet()
    encabezados = [
        'Niño', 'Aula', 'Periodo de pago', 'Fecha de inicio',
        'Fecha de término', 'Fecha de pago', 'Estado',
    ]
    filas = []
    estados = []
    for nino in ninos:
        pago = nino.pagos_del_mes[0] if nino.pagos_del_mes else None
        al_dia = bool(
            pago
            and pago.estado == 'pagado'
        )
        estados.append(al_dia)
        valores = [
            nino.nombre_completo,
            nino.aula.nombre if nino.aula else 'Sin aula',
            etiqueta_mes,
            pago.fecha_inicio.strftime('%d/%m/%Y') if pago and pago.fecha_inicio else '—',
            pago.fecha_termino.strftime('%d/%m/%Y') if pago and pago.fecha_termino else '—',
            pago.fecha_pago.strftime('%d/%m/%Y') if pago and pago.fecha_pago else '—',
            'Al día' if al_dia else 'Debe',
        ]
        filas.append(valores)

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=36,
        leftMargin=36,
        topMargin=125,
        bottomMargin=36,
    )
    title_style = ParagraphStyle(
        'PaymentReportTitle',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=18,
        textColor=colors.HexColor('#24476B'),
        alignment=1,
        spaceAfter=12,
    )
    estado_pago_etiqueta = {
        '': 'Todos',
        'al_dia': 'Al día',
        'debe': 'Debe',
    }[estado_pago]
    elements = [
        Paragraph('Reporte de pagos', title_style),
        Paragraph(
            f'Mes: {etiqueta_mes} · Hora: {hora_generacion_reporte()}',
            styles['Normal'],
        ),
        Paragraph(f'Estado actualizado al: {fecha_corte.strftime("%d/%m/%Y")}', styles['Normal']),
        Paragraph(f'Aula: {escape(aula_nombre)}', styles['Normal']),
        Paragraph(
            f'Estado de pago: {estado_pago_etiqueta}',
            styles['Normal'],
        ),
        Spacer(1, 8),
        Paragraph(
            f'Al día: {sum(estados)} &nbsp;&nbsp; Deben: {len(estados) - sum(estados)}',
            styles['Normal'],
        ),
        Spacer(1, 12),
    ]

    table = crear_tabla_pdf(
        encabezados,
        filas,
        [94, 66, 74, 72, 72, 72, 73],
    )
    table_styles = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#315F83')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('ALIGN', (2, 1), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]
    for row_index, al_dia in enumerate(estados, start=1):
        table_styles.append((
            'BACKGROUND',
            (0, row_index),
            (-1, row_index),
            colors.HexColor('#E8F5E9' if al_dia else '#FDECEA'),
        ))
        table_styles.append((
            'TEXTCOLOR',
            (6, row_index),
            (6, row_index),
            colors.HexColor('#198754' if al_dia else '#DC3545'),
        ))
    table.setStyle(TableStyle(table_styles))
    if estados:
        elements.append(table)
    else:
        elements.append(Paragraph('No hay niños matriculados para el aula seleccionada.', styles['Normal']))

    doc.build(elements, onFirstPage=dibujar_encabezado_reporte, onLaterPages=dibujar_encabezado_reporte)
    return respuesta_pdf(buffer, f'pagos_{periodo}.pdf')


@login_required
@admin_required
def reporte_estudiantes(request):
    rango = rango_mensual_reporte(request)
    if rango is None:
        return redirect('generar_reportes')
    fecha_inicio, fecha_fin, periodo, etiqueta_mes = rango

    nino_id = request.GET.get('nino', '').strip()
    if not nino_id or not nino_id.isdecimal():
        messages.error(request, 'Selecciona un estudiante para generar el reporte.')
        return redirect('generar_reportes')
    ninos = Nino.objects.filter(pk=nino_id, estado_matricula=True)
    if not ninos.exists():
        messages.error(request, 'El estudiante seleccionado no existe o no está matriculado.')
        return redirect('generar_reportes')

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=36, leftMargin=36, topMargin=125, bottomMargin=36)
    elements = []
    styles = getSampleStyleSheet()
    hora_generacion = hora_generacion_reporte()
    title_style = ParagraphStyle(
        'StudentReportTitle',
        parent=styles['Title'],
        fontName='Helvetica-Bold',
        fontSize=18,
        leading=21,
        textColor=colors.HexColor('#24476B'),
        spaceAfter=4,
    )
    subtitle_style = ParagraphStyle(
        'StudentReportSubtitle',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=10,
        textColor=colors.HexColor('#60758A'),
    )
    section_style = ParagraphStyle(
        'StudentReportSection',
        parent=styles['Heading3'],
        fontName='Helvetica-Bold',
        fontSize=11,
        leading=14,
        textColor=colors.HexColor('#315F83'),
        spaceBefore=2,
        spaceAfter=6,
    )
    summary_style = ParagraphStyle(
        'StudentReportSummary',
        parent=styles['BodyText'],
        fontName='Helvetica',
        fontSize=8,
        leading=10,
    )

    def add_table(headers, rows, widths):
        table = crear_tabla_pdf(headers, rows, widths)
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#568FC2')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F3F8FC')]),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#D5E1EB')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('RIGHTPADDING', (0, 0), (-1, -1), 6),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ]))
        elements.append(table)

    ninos = ninos.select_related('aula')
    for nino in ninos:
        asistencias = list(Asistencia.objects.filter(
            nino=nino, fecha__range=(fecha_inicio, fecha_fin)
        ).order_by('fecha'))
        bitacoras = list(Bitacora.objects.filter(
            nino=nino, fecha__range=(fecha_inicio, fecha_fin)
        ).order_by('fecha'))
        incidencias = list(Incidencia.objects.filter(
            nino=nino, fecha__range=(fecha_inicio, fecha_fin)
        ).order_by('fecha', 'hora'))
        total_presentes = sum(asistencia.estado in ('presente', 'tardanza') for asistencia in asistencias)
        total_ausentes = sum(asistencia.estado == 'ausente' for asistencia in asistencias)

        header = Table(
            [[
                [
                    Paragraph('Reporte detallado por estudiante', title_style),
                    Paragraph(
                        f'Ficha mensual · {etiqueta_mes} · '
                        f'{fecha_inicio.strftime("%d/%m/%Y")} al {fecha_fin.strftime("%d/%m/%Y")} · '
                        f'Hora: {hora_generacion}',
                        subtitle_style,
                    ),
                ],
            ]],
            colWidths=[523],
        )
        header.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#EAF5FC')),
            ('BOX', (0, 0), (-1, -1), 0.8, colors.HexColor('#D0E5F2')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 10),
            ('RIGHTPADDING', (0, 0), (-1, -1), 10),
            ('TOPPADDING', (0, 0), (-1, -1), 8),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ]))
        elements.append(header)
        elements.append(Spacer(1, 12))

        estudiante = Table(
            [[
                Paragraph(
                    f'<b>{escape(nino.nombre_completo)}</b><br/>'
                    f'Aula: {escape(nino.aula.nombre if nino.aula else "Sin aula")} '
                    f' · Edad: {f"{nino.edad} años" if nino.edad is not None else "Sin dato"}'
                    f' · Nacimiento: {nino.fecha_nacimiento.strftime("%d/%m/%Y") if nino.fecha_nacimiento else "Sin dato"}',
                    summary_style,
                ),
                Paragraph(
                    f'<b>{total_presentes}</b> presentes<br/><b>{total_ausentes}</b> ausencias',
                    summary_style,
                ),
            ]],
            colWidths=[390, 133],
        )
        estudiante.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#FFF7E8')),
            ('BOX', (0, 0), (-1, -1), 0.8, colors.HexColor('#F1D9A8')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 10),
            ('RIGHTPADDING', (0, 0), (-1, -1), 10),
            ('TOPPADDING', (0, 0), (-1, -1), 9),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 9),
        ]))
        elements.append(estudiante)

        elements.append(Spacer(1, 14))
        elements.append(Paragraph('Asistencia', section_style))
        add_table(
            ['Fecha', 'Estado', 'Ingreso', 'Salida', 'Motivo de ausencia'],
            [[
                asistencia.fecha.strftime('%d/%m/%Y'),
                asistencia.get_estado_display(),
                asistencia.hora_ingreso.strftime('%I:%M %p') if asistencia.hora_ingreso else '--:--',
                asistencia.hora_salida.strftime('%I:%M %p') if asistencia.hora_salida else '--:--',
                asistencia.motivo_ausencia,
            ] for asistencia in asistencias] or [['Sin registros', '', '', '', '']],
            [65, 75, 55, 55, 273],
        )

        elements.append(Spacer(1, 14))
        elements.append(Paragraph('Bitácora diaria', section_style))
        add_table(
            ['Fecha', 'Alimentación', 'Descanso', 'Actividades', 'Higiene', 'Estado de ánimo', 'Observaciones'],
            [[
                bitacora.fecha.strftime('%d/%m/%Y'),
                bitacora.alimentacion,
                bitacora.descanso,
                bitacora.actividades,
                bitacora.higiene,
                bitacora.get_estado_animo_display() if bitacora.estado_animo else '--',
                bitacora.observaciones,
            ] for bitacora in bitacoras] or [['Sin registros', '', '', '', '', '', '']],
            [48, 68, 62, 75, 50, 70, 150],
        )

        elements.append(Spacer(1, 14))
        elements.append(Paragraph('Incidencias', section_style))
        add_table(
            ['Fecha', 'Tipo', 'Descripción', 'Acción realizada', 'Estado', 'Apoderado informado'],
            [[
                incidencia.fecha.strftime('%d/%m/%Y'),
                incidencia.get_tipo_display(),
                incidencia.descripcion,
                incidencia.accion_realizada,
                incidencia.get_estado_display(),
                'Sí' if incidencia.comunicacion_apoderado else 'No',
            ] for incidencia in incidencias] or [['Sin registros', '', '', '', '', '']],
            [48, 65, 130, 120, 70, 90],
        )

    doc.build(
        elements,
        onFirstPage=dibujar_encabezado_reporte_detallado,
        onLaterPages=dibujar_encabezado_reporte_detallado,
    )
    return respuesta_pdf(buffer, f'reporte_estudiante_{nino_id}_{periodo}.pdf')


@login_required
@admin_required
def reporte_asistencia(request):
    """Genera reporte mensual de asistencia en PDF"""
    rango = rango_mensual_reporte(request)
    if rango is None:
        return redirect('generar_reportes')
    fecha_inicio, fecha_fin, periodo, etiqueta_mes = rango
    asistencias = Asistencia.objects.filter(
        fecha__range=(fecha_inicio, fecha_fin)
    ).select_related('nino', 'nino__aula')
    resultado = filtrar_alumno_reporte(request, asistencias)
    if resultado is None:
        return redirect('generar_reportes')
    asistencias, alumno_nombre, alumno_id = resultado
    asistencias = asistencias.order_by('nino__apellidos', 'nino__nombres', 'fecha')
    
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=100)
    elements = []
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'CustomTitle',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=18,
        textColor=colors.HexColor('#4A90D9'),
        spaceAfter=30,
        alignment=1
    )
    
    elements.append(Paragraph("Reporte de Asistencia", title_style))
    elements.append(Paragraph(
        f"Mes: {etiqueta_mes} · Hora: {hora_generacion_reporte()}",
        styles['Normal'],
    ))
    elements.append(Paragraph(f"Alumno: {escape(alumno_nombre)}", styles['Normal']))
    elements.append(Spacer(1, 20))
    
    encabezados = ['Fecha', 'Niño', 'Aula', 'Estado', 'Ingreso', 'Salida']
    filas = []
    for a in asistencias:
        filas.append([
            a.fecha.strftime('%d/%m/%Y'),
            a.nino.nombre_completo,
            a.nino.aula.nombre if a.nino.aula else 'Sin aula',
            a.get_estado_display(),
            a.hora_ingreso.strftime('%I:%M %p') if a.hora_ingreso else '--:--',
            a.hora_salida.strftime('%I:%M %p') if a.hora_salida else '--:--',
        ])
    
    if filas:
        table = crear_tabla_pdf(
            encabezados,
            filas,
            [52, 120, 95, 55, 64, 65],
        )
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#4A90D9')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ]))
        elements.append(table)
    else:
        elements.append(Paragraph("No hay registros de asistencia para este mes.", styles['Normal']))
    
    doc.build(elements, onFirstPage=dibujar_encabezado_reporte, onLaterPages=dibujar_encabezado_reporte)
    sufijo_alumno = f'_alumno_{alumno_id}' if alumno_id else ''
    return respuesta_pdf(buffer, f'asistencia_{periodo}{sufijo_alumno}.pdf')


@login_required
@admin_required
def reporte_incidencias(request):
    """Genera reporte mensual de incidencias en PDF"""
    rango = rango_mensual_reporte(request)
    if rango is None:
        return redirect('generar_reportes')
    fecha_inicio, fecha_fin, periodo, etiqueta_mes = rango
    incidencias = Incidencia.objects.filter(
        fecha__range=(fecha_inicio, fecha_fin)
    ).select_related('nino')
    resultado = filtrar_alumno_reporte(request, incidencias)
    if resultado is None:
        return redirect('generar_reportes')
    incidencias, alumno_nombre, alumno_id = resultado
    incidencias = incidencias.order_by(
        'nino__apellidos', 'nino__nombres', 'fecha', 'hora',
    )
    
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=100)
    elements = []
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'CustomTitle',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=18,
        textColor=colors.HexColor('#4A90D9'),
        spaceAfter=30,
        alignment=1
    )
    
    elements.append(Paragraph("Reporte de Incidencias", title_style))
    elements.append(Paragraph(
        f"Mes: {etiqueta_mes} · Hora: {hora_generacion_reporte()}",
        styles['Normal'],
    ))
    elements.append(Paragraph(f"Alumno: {escape(alumno_nombre)}", styles['Normal']))
    elements.append(Spacer(1, 20))
    
    encabezados = ['Niño', 'Tipo', 'Fecha', 'Descripción', 'Estado', 'Apoderado informado']
    filas = []
    for i in incidencias:
        filas.append([
            i.nino.nombre_completo,
            i.get_tipo_display(),
            i.fecha.strftime('%d/%m/%Y'),
            i.descripcion[:40] + '...' if len(i.descripcion) > 40 else i.descripcion,
            i.get_estado_display(),
            'Sí' if i.comunicacion_apoderado else 'No',
        ])
    
    if filas:
        table = crear_tabla_pdf(
            encabezados,
            filas,
            [82, 61, 50, 105, 62, 91],
        )
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#FF6B6B')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ]))
        elements.append(table)
    else:
        elements.append(Paragraph("No hay incidencias registradas para este mes.", styles['Normal']))
    
    doc.build(elements, onFirstPage=dibujar_encabezado_reporte, onLaterPages=dibujar_encabezado_reporte)
    sufijo_alumno = f'_alumno_{alumno_id}' if alumno_id else ''
    return respuesta_pdf(buffer, f'incidencias_{periodo}{sufijo_alumno}.pdf')


@login_required
@admin_required
def reporte_bitacora(request):
    """Genera reporte mensual de bitácora en PDF"""
    rango = rango_mensual_reporte(request)
    if rango is None:
        return redirect('generar_reportes')
    fecha_inicio, fecha_fin, periodo, etiqueta_mes = rango
    bitacoras = Bitacora.objects.filter(
        fecha__range=(fecha_inicio, fecha_fin)
    ).select_related('nino')
    resultado = filtrar_alumno_reporte(request, bitacoras)
    if resultado is None:
        return redirect('generar_reportes')
    bitacoras, alumno_nombre, alumno_id = resultado
    bitacoras = bitacoras.order_by('nino__apellidos', 'nino__nombres', 'fecha')
    
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=100)
    elements = []
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'CustomTitle',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=18,
        textColor=colors.HexColor('#4A90D9'),
        spaceAfter=30,
        alignment=1
    )
    
    elements.append(Paragraph("Reporte de Bitácora", title_style))
    elements.append(Paragraph(
        f"Mes: {etiqueta_mes} · Hora: {hora_generacion_reporte()}",
        styles['Normal'],
    ))
    elements.append(Paragraph(f"Alumno: {escape(alumno_nombre)}", styles['Normal']))
    elements.append(Spacer(1, 20))
    
    encabezados = ['Fecha', 'Alumno', 'Alimentación', 'Descanso', 'Estado Ánimo']
    filas = []
    for b in bitacoras:
        filas.append([
            b.fecha.strftime('%d/%m/%Y'),
            b.nino.nombre_completo,
            b.alimentacion[:30] if b.alimentacion else '--',
            b.descanso[:30] if b.descanso else '--',
            b.get_estado_animo_display() if b.estado_animo else '--',
        ])
    
    if filas:
        table = crear_tabla_pdf(
            encabezados,
            filas,
            [52, 100, 105, 78, 116],
        )
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#4facfe')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ]))
        elements.append(table)
    else:
        elements.append(Paragraph("No hay registros de bitácora para este mes.", styles['Normal']))
    
    doc.build(elements, onFirstPage=dibujar_encabezado_reporte, onLaterPages=dibujar_encabezado_reporte)
    sufijo_alumno = f'_alumno_{alumno_id}' if alumno_id else ''
    return respuesta_pdf(buffer, f'bitacora_{periodo}{sufijo_alumno}.pdf')


# ============================================
# ESTADÍSTICAS
# ============================================

@login_required
@admin_required
def estadisticas(request):
    """Vista principal de estadísticas con gráficos"""
    hoy = timezone.localdate()
    periodo = request.GET.get('periodo', 'mes')
    fecha_desde = request.GET.get('desde', '').strip()
    fecha_hasta = request.GET.get('hasta', '').strip()
    rango_personalizado = bool(fecha_desde or fecha_hasta)

    if rango_personalizado:
        try:
            if not fecha_desde or not fecha_hasta:
                raise ValueError
            fecha_inicio = date.fromisoformat(fecha_desde)
            fecha_fin = date.fromisoformat(fecha_hasta)
            if fecha_inicio > fecha_fin:
                raise ValueError
        except ValueError:
            messages.error(request, 'Selecciona un rango válido: indica ambas fechas y asegúrate de que "Desde" no sea posterior a "Hasta".')
            rango_personalizado = False
            periodo = 'mes'
            fecha_inicio = hoy.replace(day=1)
            fecha_fin = hoy
    else:
        if periodo == 'dia':
            fecha_inicio = hoy
            fecha_fin = hoy
        elif periodo == 'semana':
            fecha_inicio = hoy - timedelta(days=hoy.weekday())
            fecha_fin = hoy
        elif periodo == 'año':
            fecha_inicio = hoy.replace(month=1, day=1)
            fecha_fin = hoy
        else:
            periodo = 'mes'
            fecha_inicio = hoy.replace(day=1)
            fecha_fin = hoy

    total_ninos = Nino.objects.filter(estado_matricula=True).count()
    total_aulas = Aula.objects.count()
    
    asistencias = Asistencia.objects.filter(fecha__range=[fecha_inicio, fecha_fin])
    total_asistencias = asistencias.count()
    total_presentes = asistencias.filter(estado='presente').count()
    total_ausentes = asistencias.filter(estado='ausente').count()
    total_tardanzas = asistencias.filter(estado='tardanza').count()
    
    porcentaje_presentes = round((total_presentes / total_asistencias * 100) if total_asistencias > 0 else 0, 1)
    porcentaje_ausentes = round((total_ausentes / total_asistencias * 100) if total_asistencias > 0 else 0, 1)
    porcentaje_tardanzas = round((total_tardanzas / total_asistencias * 100) if total_asistencias > 0 else 0, 1)
    
    datos_por_aula = []
    for aula in Aula.objects.all():
        ninos_aula = Nino.objects.filter(aula=aula, estado_matricula=True)
        total_ninos_aula = ninos_aula.count()
        
        asist_aula = asistencias.filter(nino__aula=aula)
        presentes_aula = asist_aula.filter(estado='presente').count()
        ausentes_aula = asist_aula.filter(estado='ausente').count()
        tardanzas_aula = asist_aula.filter(estado='tardanza').count()
        
        datos_por_aula.append({
            'aula': aula.nombre,
            'total_ninos': total_ninos_aula,
            'presentes': presentes_aula,
            'ausentes': ausentes_aula,
            'tardanzas': tardanzas_aula,
            'total_registros': asist_aula.count(),
        })
    
    dias_labels = []
    dias_presentes = []
    dias_ausentes = []
    
    for i in range(29, -1, -1):
        fecha = hoy - timedelta(days=i)
        dias_labels.append(fecha.strftime('%d/%m'))
        dias_presentes.append(Asistencia.objects.filter(fecha=fecha, estado='presente').count())
        dias_ausentes.append(Asistencia.objects.filter(fecha=fecha, estado='ausente').count())
    
    incidencias_periodo = Incidencia.objects.filter(fecha__range=[fecha_inicio, fecha_fin])
    total_incidencias = incidencias_periodo.count()
    
    incidencias_por_tipo = {
        'accidente': incidencias_periodo.filter(tipo='accidente').count(),
        'enfermedad': incidencias_periodo.filter(tipo='enfermedad').count(),
        'comportamiento': incidencias_periodo.filter(tipo='comportamiento').count(),
        'otro': incidencias_periodo.filter(tipo='otro').count(),
    }
    
    bitacoras_periodo = Bitacora.objects.filter(fecha__range=[fecha_inicio, fecha_fin])
    total_bitacoras = bitacoras_periodo.count()
    
    estados_animo = {
        'tranquilo': bitacoras_periodo.filter(estado_animo='tranquilo').count(),
        'alegre': bitacoras_periodo.filter(estado_animo='alegre').count(),
        'cansado': bitacoras_periodo.filter(estado_animo='cansado').count(),
        'irritable': bitacoras_periodo.filter(estado_animo='irritable').count(),
        'otro': bitacoras_periodo.filter(estado_animo='otro').count(),
    }
    
    pagos_pagados = Pago.objects.filter(estado='pagado').count()
    pagos_pendientes = Pago.objects.filter(estado='pendiente').count()
    pagos_vencidos = Pago.objects.filter(estado='vencido').count()
    
    context = {
        'total_ninos': total_ninos,
        'total_aulas': total_aulas,
        'periodo': periodo,
        'rango_personalizado': rango_personalizado,
        'fecha_desde': fecha_inicio.isoformat(),
        'fecha_hasta': fecha_fin.isoformat(),
        'fecha_inicio': fecha_inicio,
        'fecha_fin': fecha_fin,
        'total_asistencias': total_asistencias,
        'total_presentes': total_presentes,
        'total_ausentes': total_ausentes,
        'total_tardanzas': total_tardanzas,
        'porcentaje_presentes': porcentaje_presentes,
        'porcentaje_ausentes': porcentaje_ausentes,
        'porcentaje_tardanzas': porcentaje_tardanzas,
        'datos_por_aula': datos_por_aula,
        'dias_labels': dias_labels,
        'dias_presentes': dias_presentes,
        'dias_ausentes': dias_ausentes,
        'total_incidencias': total_incidencias,
        'incidencias_por_tipo': incidencias_por_tipo,
        'total_bitacoras': total_bitacoras,
        'estados_animo': estados_animo,
        'pagos_pagados': pagos_pagados,
        'pagos_pendientes': pagos_pendientes,
        'pagos_vencidos': pagos_vencidos,
    }
    return render(request, 'core/estadisticas/index.html', context)


# ============================================
# CONFIGURACIÓN
# ============================================

@login_required
@admin_required
def configuracion(request):
    """Panel de configuración principal"""
    # Estadísticas generales
    total_ninos = Nino.objects.filter(estado_matricula=True).count()
    total_aulas = Aula.objects.count()
    total_usuarios = Usuario.objects.filter(estado=True).count()
    
    context = {
        'total_ninos': total_ninos,
        'total_aulas': total_aulas,
        'total_usuarios': total_usuarios,
    }
    return render(request, 'core/configuracion/index.html', context)


@login_required
@admin_required
def lista_aulas(request):
    """Lista de aulas"""
    ensure_default_aulas()
    aulas = Aula.objects.all()
    return render(request, 'core/configuracion/aulas.html', {'aulas': aulas})


@login_required
@admin_required
def crear_aula(request):
    """Crear nueva aula"""
    if request.method == 'POST':
        nombre = request.POST.get('nombre')
        capacidad = request.POST.get('capacidad')
        descripcion = request.POST.get('descripcion', '')
        
        if nombre and capacidad:
            Aula.objects.create(
                nombre=nombre,
                capacidad=int(capacidad),
                descripcion=descripcion
            )
            messages.success(request, f'Aula "{nombre}" creada correctamente')
            return redirect('lista_aulas')
        else:
            messages.error(request, 'Por favor completa los campos obligatorios')
    
    return redirect('lista_aulas')


@login_required
@admin_required
def editar_aula(request, aula_id):
    """Editar aula existente"""
    aula = get_object_or_404(Aula, id=aula_id)
    
    if request.method == 'POST':
        aula.nombre = request.POST.get('nombre', aula.nombre)
        aula.capacidad = request.POST.get('capacidad', aula.capacidad)
        aula.descripcion = request.POST.get('descripcion', aula.descripcion)
        aula.save()
        messages.success(request, f'Aula "{aula.nombre}" actualizada')
        return redirect('lista_aulas')
    
    return render(request, 'core/configuracion/editar_aula.html', {'aula': aula})


@login_required
@admin_required
def eliminar_aula(request, aula_id):
    """Eliminar aula"""
    aula = get_object_or_404(Aula, id=aula_id)
    nombre = aula.nombre
    aula.delete()
    messages.success(request, f'Aula "{nombre}" eliminada')
    return redirect('lista_aulas')


@login_required
@admin_required
def lista_usuarios(request):
    """Lista de usuarios"""
    usuarios = Usuario.objects.select_related('aula').all().order_by('-date_joined')
    aulas = Aula.objects.order_by('nombre')
    return render(
        request,
        'core/configuracion/usuarios.html',
        {'usuarios': usuarios, 'aulas': aulas},
    )


@login_required
@admin_required
def crear_usuario(request):
    """Crear nuevo usuario"""
    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        email = request.POST.get('email', '').strip()
        password = request.POST.get('password', '')
        rol = request.POST.get('rol', '').strip()
        telefono = request.POST.get('telefono', '').strip()
        aula_id = request.POST.get('aula', '').strip()

        if not all((username, email, password.strip(), rol, telefono, aula_id)):
            messages.error(request, 'Por favor completa todos los campos obligatorios.')
            return redirect('lista_usuarios')

        try:
            validate_email(email)
        except ValidationError:
            messages.error(request, 'Ingresa un correo electrónico válido.')
            return redirect('lista_usuarios')

        if rol not in dict(Usuario.ROLES):
            messages.error(request, 'Selecciona un rol válido.')
            return redirect('lista_usuarios')

        aula = None
        if aula_id:
            aula = (
                Aula.objects.filter(pk=int(aula_id)).first()
                if aula_id.isdecimal()
                else None
            )
            if aula is None:
                messages.error(request, 'Selecciona un aula válida.')
                return redirect('lista_usuarios')
        if rol == 'admin':
            aula = None

        if not re.fullmatch(r'[0-9]{9}', telefono):
            messages.error(request, 'El teléfono debe contener exactamente 9 dígitos numéricos.')
            return redirect('lista_usuarios')

        if len(password) < 8:
            messages.error(request, 'La contraseña debe tener al menos 8 caracteres.')
            return redirect('lista_usuarios')

        if Usuario.objects.filter(username=username).exists():
            messages.error(request, 'El nombre de usuario ya existe')
            return redirect('lista_usuarios')

        user = Usuario.objects.create_user(
            username=username,
            email=email,
            password=password,
            rol=rol,
            aula=aula,
            telefono=telefono
        )
        if rol == 'admin':
            user.is_staff = True
            user.is_superuser = True
        else:
            user.is_staff = False
            user.is_superuser = False
        user.save()
        messages.success(request, f'Usuario "{username}" creado correctamente')
        return redirect('lista_usuarios')

    return redirect('lista_usuarios')


@login_required
@admin_required
def editar_usuario(request, usuario_id):
    """Editar datos de un usuario"""
    usuario = get_object_or_404(Usuario, id=usuario_id)

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        email = request.POST.get('email', '').strip()
        rol = request.POST.get('rol', '').strip()
        telefono = request.POST.get('telefono', '').strip()
        password = request.POST.get('password', '').strip()
        aula_id = request.POST.get('aula', '').strip()
        errores = {}
        form_data = {
            'username': username,
            'email': email,
            'rol': rol,
            'aula_id': aula_id,
            'telefono': telefono,
        }
        if not username:
            errores['username'] = 'El nombre de usuario es obligatorio.'
        elif Usuario.objects.filter(username=username).exclude(id=usuario.id).exists():
            errores['username'] = 'Ya existe otro usuario con ese nombre.'

        if not email:
            errores['email'] = 'El correo electrónico es obligatorio.'
        else:
            try:
                validate_email(email)
            except ValidationError:
                errores['email'] = 'Ingresa un correo electrónico válido.'

        if rol not in dict(Usuario.ROLES):
            errores['rol'] = 'Selecciona un rol válido.'

        if telefono_usuario_invalido(telefono):
            errores['telefono'] = 'El teléfono debe contener exactamente 9 dígitos numéricos.'

        if not password:
            errores['password'] = 'La contraseña es obligatoria al editar el usuario.'
        elif len(password) < 8:
            errores['password'] = 'La contraseña debe tener al menos 8 caracteres.'

        aula = None
        if rol == 'cuidadora':
            if not aula_id:
                errores['aula'] = 'Selecciona un aula para la cuidadora.'
            elif not aula_id.isdecimal():
                errores['aula'] = 'Selecciona un aula válida.'
            else:
                aula = Aula.objects.filter(pk=int(aula_id)).first()
                if aula is None:
                    errores['aula'] = 'Selecciona un aula válida.'

        if errores:
            return render(
                request,
                'core/configuracion/editar_usuario.html',
                {
                    'usuario': usuario,
                    'aulas': Aula.objects.order_by('nombre'),
                    'form_data': form_data,
                    'form_errors': errores,
                },
            )

        usuario.username = username
        usuario.email = email
        usuario.rol = rol
        usuario.aula = aula if rol == 'cuidadora' else None
        usuario.telefono = telefono
        usuario.set_password(password)
        if rol == 'admin':
            usuario.is_staff = True
            usuario.is_superuser = True
        else:
            usuario.is_staff = False
            usuario.is_superuser = False
        usuario.save()

        messages.success(request, f'Usuario "{usuario.username}" actualizado correctamente')
        return redirect('lista_usuarios')

    form_data = {
        'username': usuario.username,
        'email': usuario.email,
        'rol': usuario.rol,
        'aula_id': str(usuario.aula_id or ''),
        'telefono': usuario.telefono,
    }

    return render(
        request,
        'core/configuracion/editar_usuario.html',
        {
            'usuario': usuario,
            'aulas': Aula.objects.order_by('nombre'),
            'form_data': form_data,
            'form_errors': {},
        },
    )


@login_required
@admin_required
def eliminar_usuario(request, usuario_id):
    """Eliminar un usuario"""
    usuario = get_object_or_404(Usuario, id=usuario_id)

    if usuario == request.user:
        messages.error(request, 'No puedes eliminar tu propio usuario.')
        return redirect('lista_usuarios')

    nombre = usuario.username
    usuario.delete()
    messages.success(request, f'Usuario "{nombre}" eliminado correctamente')
    return redirect('lista_usuarios')


@login_required
@admin_required
def cambiar_estado_usuario(request, usuario_id):
    """Activar/Desactivar usuario"""
    if request.method != 'POST':
        return redirect('lista_usuarios')

    usuario = get_object_or_404(Usuario, id=usuario_id)
    
    if usuario == request.user:
        messages.error(request, 'No puedes cambiar tu propio estado')
    else:
        usuario.estado = not usuario.estado
        usuario.is_active = usuario.estado
        usuario.save()
        estado = "activado" if usuario.estado else "desactivado"
        messages.success(request, f'Usuario "{usuario.username}" {estado}')
    
    return redirect('lista_usuarios')


@login_required
@admin_required
def mi_perfil(request):
    """Ver y editar perfil del usuario actual"""
    campos = ('first_name', 'last_name', 'email', 'telefono', 'direccion')
    if request.method == 'POST':
        form_data = {
            campo: request.POST.get(campo, '').strip()
            for campo in campos
        }
        form_errors = {
            campo: 'Este campo es obligatorio.'
            for campo, valor in form_data.items()
            if not valor
        }
        if form_data['email']:
            try:
                validate_email(form_data['email'])
            except ValidationError:
                form_errors['email'] = 'Ingresa un correo electrónico válido.'

        if form_errors:
            return render(
                request,
                'core/configuracion/mi_perfil.html',
                {'form_data': form_data, 'form_errors': form_errors},
            )

        for campo, valor in form_data.items():
            setattr(request.user, campo, valor)
        request.user.save()
        messages.success(request, 'Perfil actualizado correctamente')
        return redirect('mi_perfil')

    return render(
        request,
        'core/configuracion/mi_perfil.html',
        {
            'form_data': {
                campo: getattr(request.user, campo)
                for campo in campos
            },
            'form_errors': {},
        },
    )


@login_required
@admin_required
def cambiar_password(request):
    """Cambiar contraseña del usuario actual"""
    if request.method == 'POST':
        password_actual = request.POST.get('password_actual')
        password_nuevo = request.POST.get('password_nuevo')
        password_confirmar = request.POST.get('password_confirmar')
        
        if not request.user.check_password(password_actual):
            messages.error(request, 'La contraseña actual es incorrecta')
        elif password_nuevo != password_confirmar:
            messages.error(request, 'Las contraseñas nuevas no coinciden')
        elif len(password_nuevo) < 8:
            messages.error(request, 'La contraseña debe tener al menos 8 caracteres')
        else:
            request.user.set_password(password_nuevo)
            request.user.save()
            messages.success(request, 'Contraseña cambiada. Por favor inicia sesión nuevamente.')
            return redirect('login')
    
    return render(request, 'core/configuracion/cambiar_password.html')


def edad_desde_fecha_nacimiento(valor):
    try:
        nacimiento = date.fromisoformat(valor) if isinstance(valor, str) else valor
    except (TypeError, ValueError):
        return None

    hoy = timezone.localdate()
    if nacimiento > hoy:
        return None

    return hoy.year - nacimiento.year - (
        (hoy.month, hoy.day) < (nacimiento.month, nacimiento.day)
    )


def fecha_minima_nacimiento(edad_maxima=5):
    hoy = timezone.localdate()
    try:
        return hoy.replace(year=hoy.year - edad_maxima)
    except ValueError:
        return hoy.replace(year=hoy.year - edad_maxima, day=28)
