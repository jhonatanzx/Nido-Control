import os
import tempfile
import calendar
from datetime import date, datetime, time, timedelta
from io import BytesIO
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image
from reportlab.lib.pagesizes import A4
from django.core.management import call_command, CommandError
from django.test import TestCase
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from .models import Apoderado, Asistencia, Aula, Bitacora, Incidencia, MenuDiario, Nino, Pago, RegistroEntrega


class ReportHeaderTests(TestCase):
    def test_detailed_report_illustrations_are_above_content_area(self):
        from .views import dibujar_encabezado_reporte_detallado

        canvas = Mock()
        dibujar_encabezado_reporte_detallado(canvas, None)

        image_bottoms = [call.args[2] for call in canvas.drawImage.call_args_list]
        self.assertEqual(len(image_bottoms), 3)
        self.assertTrue(all(image_bottom > A4[1] - 125 for image_bottom in image_bottoms))
        logo_call = canvas.drawImage.call_args_list[-1]
        self.assertTrue(str(logo_call.args[0]).endswith('logo-pecositos.png'))
        self.assertEqual(logo_call.kwargs['width'], 72)
        self.assertEqual(logo_call.kwargs['height'], 72)

    def test_pdf_table_keeps_predefined_column_widths_with_long_text(self):
        from .views import crear_tabla_pdf

        table = crear_tabla_pdf(
            ['Nombre', 'Observación'],
            [['Nombre muy largo', 'Texto extenso ' * 20]],
            [120, 330],
        )

        self.assertEqual(table._argW, [120, 330])
        self.assertEqual(table.repeatRows, 1)


class AdminProfileRequiredFieldsTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='admin_perfil',
            password='12345678',
            first_name='Nombre previo',
            last_name='Apellido previo',
            email='previo@example.com',
            telefono='987654321',
            direccion='Dirección previa',
            rol='admin',
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(self.user)
        self.datos_validos = {
            'first_name': 'Ana',
            'last_name': 'Pérez',
            'email': 'ana@example.com',
            'telefono': '912345678',
            'direccion': 'Calle 123',
        }

    def test_formulario_perfil_marca_todos_los_datos_personales_como_obligatorios(self):
        response = self.client.get(reverse('mi_perfil'))

        self.assertEqual(response.status_code, 200)
        for campo in self.datos_validos:
            with self.subTest(campo=campo):
                self.assertContains(response, f'name="{campo}"')
                self.assertContains(response, 'required')

    def test_perfil_no_guarda_si_falta_cualquier_dato_obligatorio(self):
        for campo in self.datos_validos:
            with self.subTest(campo=campo):
                datos = self.datos_validos.copy()
                datos[campo] = '   ' if campo == 'first_name' else ''

                response = self.client.post(reverse('mi_perfil'), datos)

                self.assertEqual(response.status_code, 200)
                self.assertIn(campo, response.context['form_errors'])
                self.user.refresh_from_db()
                self.assertEqual(self.user.first_name, 'Nombre previo')
                self.assertEqual(self.user.last_name, 'Apellido previo')
                self.assertEqual(self.user.email, 'previo@example.com')
                self.assertEqual(self.user.telefono, '987654321')
                self.assertEqual(self.user.direccion, 'Dirección previa')

    def test_perfil_rechaza_correo_invalido_y_guarda_datos_completos(self):
        datos = self.datos_validos.copy()
        datos['email'] = 'correo-invalido'

        respuesta_invalida = self.client.post(reverse('mi_perfil'), datos)

        self.assertEqual(respuesta_invalida.status_code, 200)
        self.assertIn('email', respuesta_invalida.context['form_errors'])
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'previo@example.com')

        respuesta_valida = self.client.post(reverse('mi_perfil'), self.datos_validos)

        self.assertRedirects(respuesta_valida, reverse('mi_perfil'))
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, 'Ana')
        self.assertEqual(self.user.last_name, 'Pérez')
        self.assertEqual(self.user.email, 'ana@example.com')
        self.assertEqual(self.user.telefono, '912345678')
        self.assertEqual(self.user.direccion, 'Calle 123')


class MediaStoragePathTests(TestCase):
    def test_packaged_data_root_matches_executable_data_folder(self):
        from nidocontrol.settings import _resolve_data_root

        with tempfile.TemporaryDirectory() as temporary_directory:
            app_dir = Path(temporary_directory) / 'bundle' / 'app'
            app_dir.mkdir(parents=True)
            (app_dir / 'launcher.py').touch()
            local_app_data = Path(temporary_directory) / 'LocalAppData'

            data_root = _resolve_data_root(
                app_dir,
                {'LOCALAPPDATA': str(local_app_data)},
            )

        self.assertEqual(
            data_root,
            local_app_data / 'Equipo-de-Desarrollo-NidoControl' / 'NidoControl',
        )


class CuidadoraScopeTests(TestCase):
    def setUp(self):
        self.aula = Aula.objects.create(nombre='Aula Sol', capacidad=12)
        self.otra_aula = Aula.objects.create(nombre='Aula Luna', capacidad=12)
        self.cuidadora = get_user_model().objects.create_user(
            username='cuidadora_scope',
            password='123456',
            rol='cuidadora',
            aula=self.aula,
        )
        self.nino_de_aula = Nino.objects.create(
            nombres='Ana',
            apellidos='García',
            fecha_nacimiento='2020-05-10',
            sexo='F',
            aula=self.aula,
        )
        self.nino_otro_aula = Nino.objects.create(
            nombres='Mateo',
            apellidos='Rojas',
            fecha_nacimiento='2021-03-20',
            sexo='M',
            aula=self.otra_aula,
        )

    def test_cuidadora_no_puede_acceder_a_la_seccion_de_ninos(self):
        self.client.force_login(self.cuidadora)

        response = self.client.get(reverse('lista_ninos'))

        self.assertRedirects(
            response,
            reverse('asistencia_hoy'),
            fetch_redirect_response=False,
        )

        response_detalle = self.client.get(reverse('detalle_nino', args=[self.nino_otro_aula.pk]))
        self.assertRedirects(
            response_detalle,
            reverse('asistencia_hoy'),
            fetch_redirect_response=False,
        )

    def test_cuidadora_solo_ve_asistencias_de_su_aula(self):
        Asistencia.objects.create(
            nino=self.nino_de_aula,
            fecha=timezone.localdate(),
            estado='presente',
        )
        Asistencia.objects.create(
            nino=self.nino_otro_aula,
            fecha=timezone.localdate(),
            estado='ausente',
        )

        self.client.force_login(self.cuidadora)
        response = self.client.get(reverse('asistencia_hoy'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Ana García')
        self.assertNotContains(response, 'Mateo Rojas')
        self.assertContains(response, f'href="{reverse("asistencia_hoy")}"')
        self.assertContains(response, f'href="{reverse("entrega_segura")}"')
        self.assertContains(response, f'href="{reverse("bitacora_hoy")}"')
        self.assertContains(response, f'href="{reverse("lista_incidencias")}"')
        for ruta_restringida in (
            'dashboard',
            'lista_ninos',
            'generar_reportes',
            'estadisticas',
            'lista_pagos',
            'configuracion',
            'mi_perfil',
        ):
            self.assertNotContains(response, f'href="{reverse(ruta_restringida)}"')

    def test_cuidadora_puede_registrar_incidencia_de_su_aula(self):
        self.client.force_login(self.cuidadora)

        formulario = self.client.get(reverse('registrar_incidencia'))
        self.assertEqual(formulario.status_code, 200)
        self.assertContains(formulario, self.nino_de_aula.nombre_completo)
        self.assertNotContains(formulario, self.nino_otro_aula.nombre_completo)

        respuesta = self.client.post(
            reverse('registrar_incidencia'),
            {
                'nino': self.nino_de_aula.pk,
                'tipo': 'enfermedad',
                'descripcion': 'Fiebre',
            },
        )

        self.assertRedirects(respuesta, reverse('lista_incidencias'))
        self.assertTrue(
            Incidencia.objects.filter(
                nino=self.nino_de_aula,
                descripcion='Fiebre',
                usuario_registro=self.cuidadora,
            ).exists()
        )

    def test_cuidadora_no_puede_entregar_nino_de_otra_aula(self):
        apoderado = Apoderado.objects.create(
            nino=self.nino_otro_aula,
            nombres='Carlos Rojas',
            parentesco='padre',
            documento='12345678',
            telefono='987654321',
        )
        Asistencia.objects.create(
            nino=self.nino_otro_aula,
            fecha=timezone.localdate(),
            estado='presente',
        )
        self.client.force_login(self.cuidadora)

        pagina_entregas = self.client.get(reverse('entrega_segura'))
        self.assertNotContains(pagina_entregas, self.nino_otro_aula.nombre_completo)

        response = self.client.post(
            reverse('registrar_entrega', args=[self.nino_otro_aula.pk]),
            {
                'accion': 'aceptar',
                'responsable_tipo': 'apoderado',
                'responsable_id': apoderado.pk,
            },
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(RegistroEntrega.objects.filter(nino=self.nino_otro_aula).exists())
        asistencia = Asistencia.objects.get(nino=self.nino_otro_aula, fecha=timezone.localdate())
        self.assertIsNone(asistencia.hora_salida)


class PagoStatusTests(TestCase):
    def setUp(self):
        self.media_root = tempfile.TemporaryDirectory()
        self.addCleanup(self.media_root.cleanup)
        media_settings = override_settings(
            MEDIA_ROOT=self.media_root.name,
            REPORTS_ROOT=os.path.join(self.media_root.name, 'reportes'),
        )
        media_settings.enable()
        self.addCleanup(media_settings.disable)

        self.admin = get_user_model().objects.create_superuser(
            username='admin_pagos',
            email='admin@example.com',
            password='123456',
        )
        self.aula = Aula.objects.create(nombre='Aula Sol', capacidad=12)
        self.otra_aula = Aula.objects.create(nombre='Aula Luna', capacidad=12)
        self.nino = Nino.objects.create(
            nombres='Ana',
            apellidos='García',
            fecha_nacimiento='2020-05-10',
            sexo='F',
            aula=self.aula,
        )
        self.periodo = timezone.localdate().strftime('%Y-%m')
        Pago.objects.create(
            nino=self.nino,
            concepto='Mensualidad',
            periodo=self.periodo,
            monto='250.00',
            estado='pagado',
        )
        self.sin_pagos = Nino.objects.create(
            nombres='Luis',
            apellidos='Pérez',
            fecha_nacimiento='2021-02-15',
            sexo='M',
            aula=self.aula,
        )
        self.otro_nino = Nino.objects.create(
            nombres='Mateo',
            apellidos='Rojas',
            fecha_nacimiento='2021-03-20',
            sexo='M',
            aula=self.otra_aula,
        )

    def test_lista_pagos_muestra_estado_del_mes_y_deuda_en_rojo(self):
        self.client.force_login(self.admin)

        response = self.client.get(reverse('lista_pagos'), {'periodo': self.periodo})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Ana García')
        self.assertContains(response, 'Al día')
        self.assertContains(response, 'Luis Pérez')
        self.assertContains(response, 'Debe')
        self.assertNotContains(response, '250.00')
        self.assertContains(response, 'Guardar pago')

    def test_lista_pagos_muestra_fechas_y_estado_editables_por_fila(self):
        self.client.force_login(self.admin)

        response = self.client.get(reverse('lista_pagos'), {'periodo': self.periodo})

        self.assertEqual(response.status_code, 200)
        formulario = f'pago-{self.nino.pk}'
        for campo in ('fecha_inicio', 'fecha_termino', 'fecha_pago', 'estado'):
            self.assertContains(response, f'name="{campo}"')
            self.assertContains(response, f'form="{formulario}"')
        self.assertContains(response, f'<form id="{formulario}"')

    def test_lista_pagos_filtra_por_aula(self):
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse('lista_pagos'),
            {'aula': str(self.otra_aula.pk), 'periodo': self.periodo},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Mateo Rojas')
        self.assertNotContains(response, 'Ana García')
        self.assertNotContains(response, 'Luis Pérez')

    def test_lista_pagos_restringida_a_administradores(self):
        cuidadora = get_user_model().objects.create_user(
            username='cuidadora_pagos',
            password='123456',
            rol='cuidadora',
        )
        self.client.force_login(cuidadora)

        response = self.client.get(reverse('lista_pagos'))

        self.assertRedirects(response, reverse('asistencia_hoy'))

    def test_registrar_pago_marca_al_dia_sin_monto_y_actualiza_lista(self):
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse('cambiar_estado_pago', args=[self.sin_pagos.pk]),
            {
                'periodo': self.periodo,
                'dia': str(timezone.localdate().day),
                'estado': 'pagado',
                'fecha_pago': timezone.localdate().isoformat(),
                'fecha_inicio': f'{self.periodo}-01',
                'fecha_termino': date(
                    int(self.periodo[:4]),
                    int(self.periodo[5:]),
                    calendar.monthrange(int(self.periodo[:4]), int(self.periodo[5:]))[1],
                ).isoformat(),
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn(f'periodo={self.periodo}', response['Location'])
        pago = Pago.objects.get(nino=self.sin_pagos, periodo=self.periodo)
        self.assertEqual(pago.estado, 'pagado')
        self.assertEqual(pago.monto, 0)
        self.assertEqual(pago.fecha_pago, timezone.localdate())
        self.assertEqual(pago.fecha_inicio, date.fromisoformat(f'{self.periodo}-01'))
        self.assertEqual(
            pago.fecha_termino,
            date(
                int(self.periodo[:4]),
                int(self.periodo[5:]),
                calendar.monthrange(int(self.periodo[:4]), int(self.periodo[5:]))[1],
            ),
        )
        lista = self.client.get(reverse('lista_pagos'), {'periodo': self.periodo})
        self.assertContains(lista, 'Luis Pérez')
        self.assertContains(lista, 'Al día')

    def test_registrar_pago_puede_marcar_deuda_y_no_duplica_registro_mensual(self):
        self.client.force_login(self.admin)

        Pago.objects.create(
            nino=self.sin_pagos,
            concepto='Mensualidad',
            periodo=self.periodo,
            monto=0,
            estado='pagado',
        )
        pago_anterior = Pago.objects.get(nino=self.sin_pagos, periodo=self.periodo)
        response = self.client.post(
            reverse('cambiar_estado_pago', args=[self.sin_pagos.pk]),
            {
                'periodo': self.periodo,
                'dia': str(timezone.localdate().day),
                'estado': 'pendiente',
            },
        )

        self.assertEqual(response.status_code, 302)
        pagos = Pago.objects.filter(nino=self.sin_pagos, periodo=self.periodo)
        self.assertEqual(pagos.count(), 1)
        pago_anterior.refresh_from_db()
        self.assertEqual(pago_anterior.estado, 'pendiente')
        lista = self.client.get(reverse('lista_pagos'), {'periodo': self.periodo})
        self.assertContains(lista, 'Debe')

    def test_registrar_pago_rechaza_estado_y_mes_invalidos(self):
        self.client.force_login(self.admin)

        invalid_state = self.client.post(
            reverse('cambiar_estado_pago', args=[self.sin_pagos.pk]),
            {'periodo': self.periodo, 'estado': 'pagado; malicious'},
        )
        invalid_period = self.client.post(
            reverse('cambiar_estado_pago', args=[self.sin_pagos.pk]),
            {'periodo': 'mes-invalido', 'estado': 'pagado'},
        )
        missing_dates = self.client.post(
            reverse('cambiar_estado_pago', args=[self.sin_pagos.pk]),
            {
                'periodo': self.periodo,
                'dia': str(timezone.localdate().day),
                'estado': 'pagado',
            },
        )

        self.assertEqual(invalid_state.status_code, 302)
        self.assertEqual(invalid_period.status_code, 302)
        self.assertEqual(missing_dates.status_code, 302)
        self.assertFalse(Pago.objects.filter(nino=self.sin_pagos).exists())

    def test_lista_pagos_muestra_mes_actual_por_defecto(self):
        self.sin_pagos.estado_matricula = False
        self.sin_pagos.save(update_fields=['estado_matricula'])
        self.client.force_login(self.admin)

        response = self.client.get(reverse('lista_pagos'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['periodo'], self.periodo)
        self.assertContains(response, 'name="mes"')
        self.assertContains(response, 'name="anio"')
        self.assertContains(response, 'Enero')
        self.assertContains(response, 'Octubre')
        self.assertContains(response, 'name="dia"')
        self.assertContains(response, 'name="anio"')

    def test_lista_pagos_acepta_mes_y_anio_en_espanol(self):
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse('lista_pagos'),
            {'mes': '10', 'anio': '2026', 'dia': '15'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['periodo'], '2026-10')
        self.assertEqual(response.context['mes_seleccionado'], 10)
        self.assertEqual(response.context['anio_seleccionado'], 2026)
        self.assertEqual(response.context['dia_seleccionado'], 15)

    def test_lista_pagos_rechaza_anio_posterior_al_actual(self):
        self.client.force_login(self.admin)
        anio_futuro = timezone.localdate().year + 1

        response = self.client.get(
            reverse('lista_pagos'),
            {'mes': '1', 'anio': str(anio_futuro), 'dia': '1'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['anio_seleccionado'], timezone.localdate().year)
        self.assertContains(response, 'max="2026"')

    def test_estado_pagado_se_muestra_al_dia_aunque_la_fecha_sea_posterior_al_corte(self):
        self.client.force_login(self.admin)
        fecha_pago = date(timezone.localdate().year, timezone.localdate().month, 20)
        self.nino.pago_set.update(fecha_pago=fecha_pago)
        dia_corte = 10

        response = self.client.get(
            reverse('lista_pagos'),
            {
                'periodo': self.periodo,
                'dia': str(dia_corte),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'value="{fecha_pago.isoformat()}"')
        self.assertContains(response, 'Al día')
        self.assertTrue(response.context['ninos'][0].esta_al_dia)

    def test_lista_pagos_limita_dias_al_mes_seleccionado(self):
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse('lista_pagos'),
            {'mes': '2', 'anio': str(timezone.localdate().year), 'dia': '30'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['dia_seleccionado'], 28 if timezone.localdate().year % 4 else 29)
        self.assertEqual(len(response.context['dias']), response.context['dias'][-1])

    def test_reportes_incluye_formulario_de_reporte_de_pagos(self):
        self.client.force_login(self.admin)

        response = self.client.get(reverse('generar_reportes'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Reporte de pagos')
        self.assertContains(response, reverse('reporte_pagos'))
        self.assertContains(response, 'reporte-pagos-mes')
        self.assertContains(response, 'reporte-pagos-anio')
        self.assertContains(response, 'reporte-pagos-estado')
        self.assertContains(response, 'value="al_dia">Al día</option>')
        self.assertContains(response, 'value="debe">Debe</option>')
        self.assertNotContains(response, 'Día de corte')
        self.assertContains(response, 'Todas las aulas')
        self.assertNotContains(response, response.context['ruta_reportes'])

    def test_reporte_pagos_filtra_por_estado_de_pago(self):
        self.client.force_login(self.admin)
        hoy = timezone.localdate()

        with patch('core.views.crear_tabla_pdf') as crear_tabla_pdf:
            with patch('core.views.SimpleDocTemplate'):
                for estado, nombres_esperados in (
                    ('al_dia', ['Ana García']),
                    ('debe', ['Luis Pérez']),
                ):
                    with self.subTest(estado=estado):
                        response = self.client.get(
                            reverse('reporte_pagos'),
                            {
                                'mes': hoy.month,
                                'anio': hoy.year,
                                'aula': self.aula.pk,
                                'estado': estado,
                            },
                        )

                        self.assertEqual(response.status_code, 200)
                        filas = crear_tabla_pdf.call_args.args[1]
                        self.assertEqual(
                            [fila[0] for fila in filas],
                            nombres_esperados,
                        )

    def test_reporte_pagos_rechaza_estado_invalido(self):
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse('reporte_pagos'),
            {'estado': 'pagado; invalido'},
        )

        self.assertRedirects(response, reverse('generar_reportes'))

    def test_reporte_pagos_genera_pdf_para_mes_y_aula(self):
        self.client.force_login(self.admin)
        hoy = timezone.localdate()

        response = self.client.get(
            reverse('reporte_pagos'),
            {
                'mes': hoy.month,
                'anio': hoy.year,
                'aula': self.aula.pk,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('pagos_', response['Content-Disposition'])
        self.assertTrue(response.content.startswith(b'%PDF-'))

    def test_reporte_pagos_guarda_una_copia_en_carpeta_reportes(self):
        self.client.force_login(self.admin)
        hoy = timezone.localdate()

        with tempfile.TemporaryDirectory() as reports_root:
            with override_settings(REPORTS_ROOT=reports_root):
                response = self.client.get(
                    reverse('reporte_pagos'),
                    {'mes': hoy.month, 'anio': hoy.year},
                )

            ruta_pdf = os.path.join(reports_root, f'pagos_{hoy:%Y-%m}.pdf')
            self.assertTrue(os.path.isfile(ruta_pdf))
            with open(ruta_pdf, 'rb') as pdf:
                self.assertTrue(pdf.read().startswith(b'%PDF-'))

        self.assertEqual(response.status_code, 200)

    def test_reporte_pagos_ajusta_celdas_con_texto_largo(self):
        aula_larga = Aula.objects.create(nombre='Aula' * 25, capacidad=12)
        Nino.objects.create(
            nombres='Nicol' * 10,
            apellidos='Gomez' * 10,
            fecha_nacimiento='2020-05-10',
            sexo='F',
            aula=aula_larga,
        )
        self.client.force_login(self.admin)
        hoy = timezone.localdate()

        response = self.client.get(
            reverse('reporte_pagos'),
            {'mes': hoy.month, 'anio': hoy.year, 'aula': aula_larga.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF-'))

    def test_reporte_pagos_rechaza_fecha_futura(self):
        self.client.force_login(self.admin)
        fecha_futura = timezone.localdate().replace(year=timezone.localdate().year + 1)

        response = self.client.get(
            reverse('reporte_pagos'),
            {
                'mes': fecha_futura.month,
                'anio': fecha_futura.year,
                'dia': fecha_futura.day,
            },
        )

        self.assertRedirects(response, reverse('generar_reportes'))


def imagen_subida(nombre, formato, color):
    contenido = BytesIO()
    Image.new('RGB', (2, 2), color).save(contenido, format=formato)
    return SimpleUploadedFile(nombre, contenido.getvalue(), content_type=f'image/{formato.lower()}')


class NinoEditTests(TestCase):
    def setUp(self):
        self.media_root = tempfile.TemporaryDirectory()
        self.addCleanup(self.media_root.cleanup)
        media_settings = override_settings(
            MEDIA_ROOT=self.media_root.name,
            REPORTS_ROOT=os.path.join(self.media_root.name, 'reportes'),
        )
        media_settings.enable()
        self.addCleanup(media_settings.disable)

        self.user = get_user_model().objects.create_user(
            username='admin',
            password='123456',
            is_staff=True,
            is_superuser=True,
        )
        self.aula = Aula.objects.create(nombre='Aula 1', capacidad=12, descripcion='Primera aula')
        self.nino = Nino.objects.create(
            nombres='Ana',
            apellidos='García',
            fecha_nacimiento='2018-05-10',
            sexo='F',
            aula=self.aula,
            alergias='Ninguna',
            restricciones='Sin restricciones',
            informacion_medica='Sin observaciones',
        )

    def datos_apoderados_validos(self):
        return {
            'apoderado_1_nombres': 'Carlos Pérez',
            'apoderado_1_parentesco': 'padre',
            'apoderado_1_documento': '11111111',
            'apoderado_1_telefono': '987654321',
            'apoderado_1_correo': 'carlos@example.com',
            'apoderado_1_direccion': 'Calle 1',
            'apoderado_2_nombres': 'María Pérez',
            'apoderado_2_parentesco': 'padre',
            'apoderado_2_documento': '22222222',
            'apoderado_2_telefono': '912345678',
            'apoderado_2_correo': 'maria@example.com',
            'apoderado_2_direccion': 'Calle 2',
        }

    def fecha_nacimiento_valida(self):
        return (timezone.localdate() - timedelta(days=3 * 365)).isoformat()

    def datos_nino_validos(self):
        return {
            'nombres': 'Luis',
            'apellidos': 'Pérez',
            'fecha_nacimiento': self.fecha_nacimiento_valida(),
            'sexo': 'M',
            'aula': str(self.aula.pk),
            'alergias': 'Ninguna',
            'restricciones': 'Ninguna',
            'informacion_medica': 'Sin observaciones',
            **self.datos_apoderados_validos(),
            'foto': imagen_subida('foto_nino.jpg', 'JPEG', 'blue'),
        }

    def test_registrar_nino_crea_pago_pendiente_para_el_mes_actual(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('registrar_nino'),
            {**self.datos_nino_validos(), 'nombres': 'Luis'},
        )

        self.assertEqual(response.status_code, 302)
        nino = Nino.objects.get(nombres='Luis', apellidos='Pérez')
        pago = Pago.objects.get(nino=nino)
        self.assertEqual(pago.periodo, timezone.localdate().strftime('%Y-%m'))
        self.assertEqual(pago.estado, 'pendiente')
        self.assertIsNone(pago.fecha_pago)
        self.assertIsNone(pago.fecha_inicio)
        self.assertIsNone(pago.fecha_termino)

    def test_imprimir_ficha_inscripcion_genera_pdf_sin_guardar_matricula(self):
        self.client.force_login(self.user)
        total_ninos = Nino.objects.count()

        response = self.client.post(
            reverse('imprimir_ficha_inscripcion'),
            self.datos_nino_validos(),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('inline;', response['Content-Disposition'])
        self.assertTrue(response.content.startswith(b'%PDF-'))
        self.assertEqual(Nino.objects.count(), total_ninos)

    def test_formulario_registro_nino_muestra_boton_imprimir_ficha(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('registrar_nino'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Imprimir ficha')
        self.assertContains(response, f'formaction="{reverse("imprimir_ficha_inscripcion")}"')
        self.assertContains(response, 'formtarget="_blank"')

    def test_imprimir_ficha_inscripcion_rechaza_foto_no_jpg(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('imprimir_ficha_inscripcion'),
            {
                **self.datos_nino_validos(),
                'foto': imagen_subida('foto.png', 'PNG', 'blue'),
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'La foto debe estar en formato .jpg o .jpeg.', status_code=400)

    def test_registro_admin_desde_login_crea_usuario_admin(self):
        response = self.client.post(
            reverse('registro_admin'),
            {
                'username': 'admin_nuevo',
                'email': 'nuevo@admin.com',
                'password': '12345678',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, reverse('login'))
        self.assertTrue(get_user_model().objects.filter(username='admin_nuevo', rol='admin').exists())
        self.assertTrue(get_user_model().objects.get(username='admin_nuevo').is_superuser)

    def test_login_muestra_solo_boton_para_registrar_admin(self):
        response = self.client.get(reverse('login'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Registrar administrador')
        self.assertNotContains(response, 'Crea tu usuario')
        self.assertContains(response, 'Privacidad protegida • Acceso seguro a tus datos')
        self.assertContains(response, 'Versión 1.1.0')

    def test_get_editar_nino_renders_form(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('editar_nino', args=[self.nino.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Editar Niño')
        self.assertContains(response, 'Ana')
        self.assertContains(response, 'García')
        self.assertContains(response, 'name="apoderado_1_nombres" value="" required')
        self.assertContains(response, 'name="apoderado_2_direccion" value="" required')
        self.assertContains(response, 'beforeunload')
        self.assertContains(response, 'cancelar-formulario-nino')

    def test_sugerencias_medicas_aparecen_en_registro_y_edicion(self):
        self.client.force_login(self.user)

        for ruta in (
            reverse('registrar_nino'),
            reverse('editar_nino', args=[self.nino.id]),
        ):
            with self.subTest(ruta=ruta):
                response = self.client.get(ruta)
                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response,
                    'placeholder="Ej.: asma, epilepsia, diabetes, afección cardíaca..."',
                )
                self.assertContains(
                    response,
                    'placeholder="Ej.: leche, huevo, maní o frutos secos..."',
                )
                self.assertContains(
                    response,
                    'placeholder="Ej.: sin lactosa, sin gluten, vegetariana..."',
                )
                self.assertNotContains(response, 'data-sugerencia-campo')

    def test_pestana_ninos_se_resalta_en_todas_sus_pantallas(self):
        self.client.force_login(self.user)

        for ruta in (
            reverse('lista_ninos'),
            reverse('registrar_nino'),
            reverse('detalle_nino', args=[self.nino.pk]),
            reverse('editar_nino', args=[self.nino.pk]),
        ):
            with self.subTest(ruta=ruta):
                response = self.client.get(ruta)
                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response,
                    f'href="{reverse("lista_ninos")}" aria-current="page"',
                )

    def test_post_editar_nino_updates_data(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Ana María',
                'apellidos': 'Pérez García',
                'fecha_nacimiento': self.fecha_nacimiento_valida(),
                'sexo': 'F',
                'aula': str(self.aula.id),
                'alergias': 'Polen',
                'restricciones': 'No tomar leche',
                'informacion_medica': 'Revisar cada 6 meses',
                **self.datos_apoderados_validos(),
            },
        )

        self.nino.refresh_from_db()
        self.assertRedirects(response, reverse('detalle_nino', args=[self.nino.id]))
        self.assertEqual(self.nino.nombres, 'Ana María')
        self.assertEqual(self.nino.apellidos, 'Pérez García')
        self.assertEqual(self.nino.alergias, 'Polen')
        self.assertEqual(self.nino.restricciones, 'No tomar leche')
        self.assertEqual(self.nino.informacion_medica, 'Revisar cada 6 meses')

    def test_editar_nino_rechaza_si_faltan_apoderados_obligatorios(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Nombre que no debe guardarse',
                'apellidos': 'García',
                'fecha_nacimiento': self.fecha_nacimiento_valida(),
                'sexo': 'F',
            },
        )

        self.nino.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Completa todos los campos del apoderado 1.')
        self.assertContains(response, 'Completa todos los campos del apoderado 2.')
        self.assertEqual(self.nino.nombres, 'Ana')
        self.assertFalse(self.nino.apoderados.exists())

    def test_editar_nino_rechaza_dni_con_letras_o_longitud_incorrecta(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Nombre que no debe guardarse',
                'apellidos': 'García',
                'fecha_nacimiento': self.fecha_nacimiento_valida(),
                'sexo': 'F',
                **self.datos_apoderados_validos(),
                'apoderado_1_nombres': 'Carlos García',
                'apoderado_1_parentesco': 'padre',
                'apoderado_1_documento': '1234AB78',
                'apoderado_1_telefono': '987654321',
            },
        )

        self.nino.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'debe contener exactamente 8 dígitos numéricos')
        self.assertEqual(self.nino.nombres, 'Ana')
        self.assertFalse(self.nino.apoderados.exists())

    def test_registrar_nino_rechaza_dni_con_caracteres_no_numericos(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('registrar_nino'),
            {
                **self.datos_nino_validos(),
                'nombres': 'Luis',
                'apoderado_1_nombres': 'Carlos Pérez',
                'apoderado_1_parentesco': 'padre',
                'apoderado_1_documento': '1234567-',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'debe contener exactamente 8 dígitos numéricos')
        self.assertFalse(Nino.objects.filter(nombres='Luis', apellidos='Pérez').exists())

    def test_registrar_nino_rechaza_foto_que_no_sea_jpg(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('registrar_nino'),
            {
                **self.datos_nino_validos(),
                'nombres': 'Luis',
                'foto': imagen_subida('foto.png', 'PNG', 'blue'),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'La foto debe estar en formato .jpg o .jpeg.')
        self.assertFalse(Nino.objects.filter(nombres='Luis', apellidos='Pérez').exists())

    def test_registrar_nino_acepta_jpeg_y_guarda_como_jpg(self):
        self.client.force_login(self.user)
        datos = self.datos_nino_validos()
        datos['foto'] = imagen_subida('foto_nino.jpeg', 'JPEG', 'blue')

        response = self.client.post(reverse('registrar_nino'), datos)

        self.assertEqual(response.status_code, 302)
        nino = Nino.objects.get(nombres='Luis', apellidos='Pérez')
        self.assertEqual(nino.foto.name, 'fotos_ninos/foto_nino.jpg')
        with Image.open(nino.foto.path) as foto_guardada:
            self.assertEqual(foto_guardada.format, 'JPEG')

    def test_registrar_nino_rechaza_telefono_de_apoderado_invalido(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('registrar_nino'),
            {
                **self.datos_nino_validos(),
                'nombres': 'Luis',
                'apoderado_1_nombres': 'Carlos Pérez',
                'apoderado_1_parentesco': 'padre',
                'apoderado_1_documento': '12345678',
                'apoderado_1_telefono': '12345AB89',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'El teléfono del apoderado 1 debe contener exactamente 9 dígitos numéricos.')
        self.assertFalse(Nino.objects.filter(nombres='Luis', apellidos='Pérez').exists())

    def test_editar_nino_rechaza_telefono_de_tercer_apoderado_invalido(self):
        apoderado = Apoderado.objects.create(
            nino=self.nino,
            nombres='Luis García',
            parentesco='abuelo',
            documento='33333333',
            telefono='923456789',
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Ana Editada',
                'apellidos': 'García',
                'fecha_nacimiento': self.fecha_nacimiento_valida(),
                'sexo': 'F',
                **self.datos_apoderados_validos(),
                'apoderado_3_nombres': 'Luis García',
                'apoderado_3_parentesco': 'abuelo',
                'apoderado_3_documento': '33333333',
                'apoderado_3_telefono': '12345678',
                'apoderado_3_correo': 'luis@example.com',
                'apoderado_3_direccion': 'Calle 3',
            },
        )

        self.nino.refresh_from_db()
        apoderado.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'El teléfono del apoderado 3 debe contener exactamente 9 dígitos numéricos.')
        self.assertEqual(self.nino.nombres, 'Ana')
        self.assertEqual(apoderado.telefono, '923456789')

    def test_registrar_nino_rechaza_fecha_nacimiento_futura(self):
        self.client.force_login(self.user)
        formulario = self.client.get(reverse('registrar_nino'))
        self.assertContains(formulario, f'max="{timezone.localdate().isoformat()}"')
        fecha_futura = (timezone.localdate() + timedelta(days=1)).isoformat()

        response = self.client.post(
            reverse('registrar_nino'),
            {
                **self.datos_nino_validos(),
                'nombres': 'Luis',
                'apellidos': 'Pérez',
                'fecha_nacimiento': fecha_futura,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'La fecha de nacimiento no puede ser posterior a la fecha actual.')
        self.assertFalse(Nino.objects.filter(nombres='Luis', apellidos='Pérez').exists())

    def test_editar_nino_rechaza_fecha_nacimiento_futura(self):
        self.client.force_login(self.user)
        fecha_futura = (timezone.localdate() + timedelta(days=1)).isoformat()

        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Nombre que no debe guardarse',
                'apellidos': 'García',
                'fecha_nacimiento': fecha_futura,
                'sexo': 'F',
            },
        )

        self.nino.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'La fecha de nacimiento no puede ser posterior a la fecha actual.')
        self.assertEqual(self.nino.fecha_nacimiento.isoformat(), '2018-05-10')
        self.assertEqual(self.nino.nombres, 'Ana')

    def test_editar_nino_reemplaza_foto_jpg_y_elimina_archivo_anterior(self):
        self.nino.foto = imagen_subida('foto_anterior.jpg', 'JPEG', 'red')
        self.nino.save()
        ruta_anterior = self.nino.foto.path
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Ana',
                'apellidos': 'García',
                'fecha_nacimiento': self.fecha_nacimiento_valida(),
                'sexo': 'F',
                **self.datos_apoderados_validos(),
                'foto': imagen_subida('foto_nueva.jpg', 'JPEG', 'blue'),
            },
        )

        self.nino.refresh_from_db()
        self.assertRedirects(response, reverse('detalle_nino', args=[self.nino.id]))
        self.assertEqual(self.nino.foto.name, 'fotos_ninos/foto_nueva.jpg')
        with Image.open(self.nino.foto.path) as foto_guardada:
            self.assertEqual(foto_guardada.format, 'JPEG')
        self.assertFalse(os.path.exists(ruta_anterior))
        self.assertTrue(os.path.exists(self.nino.foto.path))

    def test_editar_nino_acepta_jpeg_y_guarda_como_jpg(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Ana',
                'apellidos': 'García',
                'fecha_nacimiento': self.fecha_nacimiento_valida(),
                'sexo': 'F',
                **self.datos_apoderados_validos(),
                'foto': imagen_subida('foto_nueva.jpeg', 'JPEG', 'blue'),
            },
        )

        self.nino.refresh_from_db()
        self.assertRedirects(response, reverse('detalle_nino', args=[self.nino.id]))
        self.assertEqual(self.nino.foto.name, 'fotos_ninos/foto_nueva.jpg')
        with Image.open(self.nino.foto.path) as foto_guardada:
            self.assertEqual(foto_guardada.format, 'JPEG')

    def test_editar_nino_rechaza_foto_que_no_sea_jpg_y_conserva_la_actual(self):
        self.nino.foto = imagen_subida('foto_actual.jpg', 'JPEG', 'red')
        self.nino.save()
        ruta_anterior = self.nino.foto.path
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Ana',
                'apellidos': 'García',
                'fecha_nacimiento': self.fecha_nacimiento_valida(),
                'sexo': 'F',
                'foto': imagen_subida('foto_nueva.png', 'PNG', 'blue'),
            },
        )

        self.nino.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'La foto debe estar en formato .jpg o .jpeg.')
        self.assertEqual(self.nino.foto.name, 'fotos_ninos/foto_actual.jpg')
        self.assertTrue(os.path.exists(ruta_anterior))

    def test_editar_nino_rechaza_archivo_no_jpeg_renombrado_como_jpg(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Ana',
                'apellidos': 'García',
                'fecha_nacimiento': self.fecha_nacimiento_valida(),
                'sexo': 'F',
                'foto': imagen_subida('foto_falsa.jpg', 'GIF', 'blue'),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'El archivo seleccionado no es una imagen JPG válida.')
        self.nino.refresh_from_db()
        self.assertFalse(self.nino.foto)

    def test_editar_nino_conserva_foto_actual_si_no_se_reemplaza(self):
        self.nino.foto = imagen_subida('foto_actual.jpg', 'JPEG', 'green')
        self.nino.save()
        ruta_foto = self.nino.foto.path
        self.client.force_login(self.user)

        response = self.client.get(reverse('editar_nino', args=[self.nino.id]))

        self.nino.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Foto actual')
        self.assertNotContains(response, 'Eliminar foto actual')
        self.assertNotContains(response, 'name="eliminar_foto"')
        self.assertTrue(self.nino.foto)
        self.assertTrue(os.path.exists(ruta_foto))

    def test_editar_nino_puede_guardar_apoderados(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Ana',
                'apellidos': 'García',
                'fecha_nacimiento': self.fecha_nacimiento_valida(),
                'sexo': 'F',
                'apoderado_1_nombres': 'Carlos García',
                'apoderado_1_parentesco': 'padre',
                'apoderado_1_documento': '12345678',
                'apoderado_1_telefono': '987654321',
                'apoderado_1_correo': 'carlos@example.com',
                'apoderado_1_direccion': 'Calle 1',
                'apoderado_2_nombres': 'María García',
                'apoderado_2_parentesco': 'otro',
                'apoderado_2_documento': '87654321',
                'apoderado_2_telefono': '912345678',
                'apoderado_2_correo': 'maria@example.com',
                'apoderado_2_direccion': 'Calle 2',
                'apoderado_3_nombres': 'Luis García',
                'apoderado_3_parentesco': 'abuelo',
                'apoderado_3_documento': '33333333',
                'apoderado_3_telefono': '923456789',
                'apoderado_3_correo': 'luis@example.com',
                'apoderado_3_direccion': 'Calle 3',
            },
        )

        self.assertRedirects(response, reverse('detalle_nino', args=[self.nino.id]))
        self.assertEqual(self.nino.apoderados.count(), 3)
        self.assertTrue(self.nino.apoderados.filter(documento='12345678').exists())
        self.assertTrue(self.nino.apoderados.filter(documento='87654321').exists())
        self.assertTrue(self.nino.apoderados.filter(documento='33333333', nombres='Luis García').exists())

    def test_editar_nino_muestra_tercer_apoderado_guardado(self):
        Apoderado.objects.create(
            nino=self.nino,
            nombres='Carlos García',
            parentesco='padre',
            documento='11111111',
            telefono='911111111',
        )
        Apoderado.objects.create(
            nino=self.nino,
            nombres='María García',
            parentesco='madre',
            documento='22222222',
            telefono='922222222',
        )
        tercer_apoderado = Apoderado.objects.create(
            nino=self.nino,
            nombres='Luis García',
            parentesco='abuelo',
            documento='33333333',
            telefono='923456789',
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse('editar_nino', args=[self.nino.id]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['apoderados']), 3)
        self.assertContains(response, 'Editar tercer apoderado')
        self.assertContains(response, 'id="tercerApoderadoEditar"')
        self.assertContains(response, f'value="{tercer_apoderado.nombres}"')
        self.assertContains(response, f'value="{tercer_apoderado.documento}"')

        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Ana',
                'apellidos': 'García',
                'fecha_nacimiento': self.fecha_nacimiento_valida(),
                'sexo': 'F',
                **self.datos_apoderados_validos(),
                'apoderado_1_nombres': 'Carlos García',
                'apoderado_1_parentesco': 'padre',
                'apoderado_1_documento': '11111111',
                'apoderado_1_telefono': '911111111',
                'apoderado_2_nombres': 'María García',
                'apoderado_2_parentesco': 'madre',
                'apoderado_2_documento': '22222222',
                'apoderado_2_telefono': '922222222',
                'apoderado_3_nombres': 'Luis García Actualizado',
                'apoderado_3_parentesco': 'abuelo',
                'apoderado_3_documento': '33333334',
                'apoderado_3_telefono': '923456789',
                'apoderado_3_correo': 'luis@example.com',
                'apoderado_3_direccion': 'Calle 3',
            },
        )

        tercer_apoderado.refresh_from_db()
        self.assertRedirects(response, reverse('detalle_nino', args=[self.nino.id]))
        self.assertEqual(self.nino.apoderados.count(), 3)
        self.assertEqual(tercer_apoderado.nombres, 'Luis García Actualizado')
        self.assertEqual(tercer_apoderado.documento, '33333334')

    def test_registrar_nino_puede_guardar_dos_apoderados(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('registrar_nino'),
            {
                **self.datos_nino_validos(),
                'nombres': 'Luis',
            },
        )

        self.assertRedirects(response, reverse('lista_ninos'))
        nino = Nino.objects.get(nombres='Luis', apellidos='Pérez')
        self.assertEqual(nino.apoderados.count(), 2)
        self.assertTrue(nino.apoderados.filter(documento='11111111').exists())
        self.assertTrue(nino.apoderados.filter(documento='22222222').exists())

    def test_registrar_nino_rechaza_si_faltan_apoderados_obligatorios(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('registrar_nino'),
            {},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Completa todos los campos del apoderado 1.')
        self.assertContains(response, 'Completa todos los campos del apoderado 2.')
        self.assertFalse(Nino.objects.exists())

    def test_registrar_nino_rechaza_apoderado_tercero_con_campos_parciales(self):
        self.client.force_login(self.user)
        datos = self.datos_nino_validos()
        datos['apoderado_3_nombres'] = 'Ana López'

        response = self.client.post(reverse('registrar_nino'), datos)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Completa todos los campos del apoderado 3.')
        self.assertFalse(Nino.objects.filter(nombres='Luis', apellidos='Pérez').exists())

    def test_registrar_nino_puede_agregar_un_tercer_apoderado_desplegable(self):
        self.client.force_login(self.user)

        formulario = self.client.get(reverse('registrar_nino'))
        self.assertContains(formulario, 'Agregar tercer apoderado')
        self.assertContains(formulario, 'id="tercerApoderado"')
        self.assertContains(formulario, 'name="apoderado_3_nombres"')
        self.assertContains(
            formulario,
            'name="apoderado_3_nombres" placeholder="Ej: Ana López">',
        )
        self.assertContains(formulario, 'name="foto" accept=".jpg,.jpeg,image/jpeg">')
        self.assertContains(formulario, 'name="apoderado_1_nombres" placeholder="Ej: María López" required')
        self.assertContains(formulario, 'name="apoderado_2_nombres" placeholder="Ej: Juan López" required')
        self.assertNotContains(formulario, 'name="apoderado_3_nombres" placeholder="Ej: Ana López" required')

        response = self.client.post(
            reverse('registrar_nino'),
            {
                **self.datos_nino_validos(),
                'nombres': 'Lucía',
                'apellidos': 'Ramírez',
                'apoderado_1_nombres': 'Carlos Ramírez',
                'apoderado_1_parentesco': 'padre',
                'apoderado_1_documento': '11111111',
                'apoderado_1_telefono': '987654321',
                'apoderado_2_nombres': 'María Ramírez',
                'apoderado_2_parentesco': 'padre',
                'apoderado_2_documento': '22222222',
                'apoderado_2_telefono': '987654322',
                'apoderado_3_nombres': 'Ana Ramírez',
                'apoderado_3_parentesco': 'abuelo',
                'apoderado_3_documento': '33333333',
                'apoderado_3_telefono': '987654323',
                'apoderado_3_correo': 'ana@example.com',
                'apoderado_3_direccion': 'Calle 3',
            },
        )

        self.assertRedirects(response, reverse('lista_ninos'))
        nino = Nino.objects.get(nombres='Lucía', apellidos='Ramírez')
        self.assertEqual(nino.apoderados.count(), 3)
        self.assertTrue(nino.apoderados.filter(documento='33333333', nombres='Ana Ramírez').exists())

    def test_cuidadora_puede_usar_asistencia_pero_no_registrar_ninos(self):
        cuidadora = get_user_model().objects.create_user(
            username='cuidadora',
            password='123456',
            rol='cuidadora',
            is_staff=False,
            is_superuser=False,
        )
        self.client.force_login(cuidadora)

        asistencia_response = self.client.get(reverse('asistencia_hoy'))
        self.assertEqual(asistencia_response.status_code, 200)
        self.assertContains(asistencia_response, 'No tienes un aula asignada')
        self.assertNotContains(asistencia_response, self.nino.nombre_completo)

        registro_response = self.client.get(reverse('registrar_nino'))
        self.assertEqual(registro_response.status_code, 302)
        self.assertRedirects(registro_response, reverse('asistencia_hoy'))

    def test_cuidadora_accede_a_incidencias_sin_perder_restricciones_admin(self):
        cuidadora = get_user_model().objects.create_user(
            username='cuidadora_acceso',
            password='123456',
            rol='cuidadora',
            is_staff=False,
            is_superuser=False,
            aula=self.aula,
        )
        apoderado = Apoderado.objects.create(
            nino=self.nino,
            nombres='Carlos Pérez',
            parentesco='padre',
            documento='12345678',
            telefono='987654321',
        )
        Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='presente',
        )
        self.client.force_login(cuidadora)

        dashboard = self.client.get(reverse('dashboard'))
        self.assertRedirects(dashboard, reverse('asistencia_hoy'))

        entrega_segura = self.client.get(reverse('entrega_segura'))
        self.assertEqual(entrega_segura.status_code, 200)
        self.assertContains(entrega_segura, 'Entrega segura de niños')
        self.assertContains(entrega_segura, 'DNI 12345678')
        self.assertContains(entrega_segura, 'Aceptar entrega')
        self.assertContains(entrega_segura, 'No coincide DNI')
        self.assertNotContains(entrega_segura, 'name="documento"')
        self.assertNotContains(entrega_segura, 'Solo lectura')
        self.assertContains(entrega_segura, 'aria-current="page"')
        entrega = self.client.post(
            reverse('registrar_entrega', args=[self.nino.pk]),
            {
                'accion': 'aceptar',
                'responsable_tipo': 'apoderado',
                'responsable_id': apoderado.pk,
            },
        )
        self.assertRedirects(entrega, reverse('entrega_segura'))
        registro = RegistroEntrega.objects.get(nino=self.nino)
        self.assertEqual(registro.apoderado, apoderado)
        self.assertEqual(registro.usuario_verifica, cuidadora)

        bitacora_lista = self.client.get(reverse('bitacora_hoy'))
        self.assertEqual(bitacora_lista.status_code, 200)
        self.assertContains(bitacora_lista, 'href="/bitacora/" aria-current="page"')
        bitacora = Bitacora.objects.get(nino=self.nino, fecha=timezone.localdate())
        self.assertContains(bitacora_lista, 'Registrar')
        self.assertContains(bitacora_lista, reverse('registrar_bitacora', args=[bitacora.pk]))
        actualizacion = self.client.post(
            reverse('registrar_bitacora', args=[bitacora.pk]),
            {'actividades': 'Pintura'},
        )
        self.assertRedirects(actualizacion, reverse('bitacora_hoy'))
        bitacora.refresh_from_db()
        self.assertEqual(bitacora.actividades, 'Pintura')

        for ruta_restringida in (
            'lista_ninos',
            'menu_diario',
            'mi_perfil',
            'cambiar_password',
            'generar_reportes',
            'estadisticas',
            'configuracion',
        ):
            respuesta = self.client.get(reverse(ruta_restringida))
            self.assertRedirects(
                respuesta,
                reverse('asistencia_hoy'),
                fetch_redirect_response=False,
            )

    def test_cuidadora_no_puede_ver_ni_editar_bitacora_de_otra_aula(self):
        otra_aula = Aula.objects.create(nombre='Aula 2', capacidad=12)
        otro_nino = Nino.objects.create(
            nombres='Luis',
            apellidos='Pérez',
            fecha_nacimiento='2020-01-15',
            sexo='M',
            aula=otra_aula,
        )
        bitacora_ajena = Bitacora.objects.create(
            nino=otro_nino,
            fecha=timezone.localdate(),
        )
        cuidadora = get_user_model().objects.create_user(
            username='cuidadora_aula_restringida',
            password='123456',
            rol='cuidadora',
            aula=self.aula,
        )
        self.client.force_login(cuidadora)

        pagina_bitacora = self.client.get(reverse('bitacora_hoy'))
        respuesta_bitacora = self.client.post(
            reverse('registrar_bitacora', args=[bitacora_ajena.pk]),
            {'actividades': 'Información actualizada'},
        )
        respuesta_incidencia = self.client.post(
            reverse('registrar_incidencia'),
            {
                'nino': otro_nino.pk,
                'tipo': 'accidente',
                'descripcion': 'No autorizada',
            },
        )

        self.assertNotContains(pagina_bitacora, 'Luis Pérez')
        self.assertNotContains(pagina_bitacora, 'Aula 2')
        self.assertEqual(respuesta_bitacora.status_code, 404)
        self.assertEqual(respuesta_incidencia.status_code, 404)
        bitacora_ajena.refresh_from_db()
        self.assertEqual(bitacora_ajena.actividades, '')
        self.assertFalse(Incidencia.objects.filter(nino=otro_nino).exists())

        incidencia_local = Incidencia.objects.create(
            nino=self.nino,
            tipo='enfermedad',
            descripcion='Fiebre',
            usuario_registro=cuidadora,
        )
        incidencia_ajena = Incidencia.objects.create(
            nino=otro_nino,
            tipo='accidente',
            descripcion='Caída',
            usuario_registro=cuidadora,
        )
        lista_incidencias = self.client.get(reverse('lista_incidencias'))
        self.assertEqual(lista_incidencias.status_code, 200)
        self.assertContains(lista_incidencias, 'Fiebre')
        self.assertNotContains(lista_incidencias, 'Caída')
        self.assertContains(lista_incidencias, 'Detalle de incidencias')
        detalle_local = self.client.get(
            reverse('detalle_incidencia', args=[incidencia_local.pk])
        )
        self.assertEqual(detalle_local.status_code, 200)
        detalle_ajeno = self.client.get(
            reverse('detalle_incidencia', args=[incidencia_ajena.pk])
        )
        self.assertRedirects(detalle_ajeno, reverse('lista_incidencias'))

    def test_cuidadora_solo_edita_asistencia_de_su_aula(self):
        otra_aula = Aula.objects.create(nombre='Aula 2', capacidad=12)
        otro_nino = Nino.objects.create(
            nombres='Luis',
            apellidos='Pérez',
            fecha_nacimiento='2020-01-15',
            sexo='M',
            aula=otra_aula,
        )
        asistencia_propia = Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='ausente',
        )
        asistencia_ajena = Asistencia.objects.create(
            nino=otro_nino,
            fecha=timezone.localdate(),
            estado='ausente',
        )
        cuidadora = get_user_model().objects.create_user(
            username='cuidadora_pollitos',
            password='123456',
            rol='cuidadora',
            aula=self.aula,
        )
        self.client.force_login(cuidadora)

        pagina = self.client.get(reverse('asistencia_hoy'))

        self.assertContains(pagina, self.nino.nombre_completo)
        self.assertNotContains(pagina, otro_nino.nombre_completo)

        hora_registro = timezone.make_aware(
            datetime.combine(timezone.localdate(), time(9, 0))
        )
        with patch('core.views.timezone.localtime', return_value=hora_registro):
            registro_propio = self.client.post(
                reverse('registrar_asistencia', args=[asistencia_propia.pk]),
                {'estado': 'presente'},
            )
        self.assertRedirects(registro_propio, reverse('asistencia_hoy'))
        asistencia_propia.refresh_from_db()
        self.assertEqual(asistencia_propia.estado, 'presente')
        salida_propia = self.client.post(
            reverse('registrar_salida', args=[asistencia_propia.pk]),
        )
        self.assertRedirects(salida_propia, reverse('asistencia_hoy'))
        asistencia_propia.refresh_from_db()
        self.assertIsNotNone(asistencia_propia.hora_salida)

        pagina = self.client.get(reverse('asistencia_hoy'))
        self.assertNotContains(
            pagina,
            reverse('registrar_asistencia', args=[asistencia_ajena.pk]),
        )
        registro_ajeno = self.client.post(
            reverse('registrar_asistencia', args=[asistencia_ajena.pk]),
            {'estado': 'presente'},
        )
        self.assertEqual(registro_ajeno.status_code, 404)
        asistencia_ajena.refresh_from_db()
        self.assertEqual(asistencia_ajena.estado, 'ausente')
        salida_ajena = self.client.post(
            reverse('registrar_salida', args=[asistencia_ajena.pk]),
        )
        self.assertEqual(salida_ajena.status_code, 404)
        asistencia_ajena.refresh_from_db()
        self.assertIsNone(asistencia_ajena.hora_salida)

        cuidadora_sin_aula = get_user_model().objects.create_user(
            username='cuidadora_sin_aula',
            password='123456',
            rol='cuidadora',
        )
        self.client.force_login(cuidadora_sin_aula)
        sin_aula = self.client.post(
            reverse('registrar_asistencia', args=[asistencia_ajena.pk]),
            {'estado': 'ausente'},
        )
        self.assertEqual(sin_aula.status_code, 404)
        asistencia_ajena.refresh_from_db()
        self.assertEqual(asistencia_ajena.estado, 'ausente')
        self.assertIsNone(asistencia_ajena.usuario_registro)

    def test_admin_puede_desactivar_y_reactivar_matricula_desde_lista_de_ninos(self):
        nino = Nino.objects.create(
            nombres='Luis',
            apellidos='Pérez',
            fecha_nacimiento='2020-01-15',
            sexo='M',
        )
        self.client.force_login(self.user)

        lista = self.client.get(reverse('lista_ninos'))
        self.assertContains(lista, 'Desactivar matrícula')
        self.assertContains(lista, 'bi bi-eye" aria-hidden="true"></i> Ver')
        self.assertContains(lista, 'bi bi-pencil" aria-hidden="true"></i> Editar')

        response = self.client.post(reverse('cambiar_estado_nino', args=[nino.id]))
        nino.refresh_from_db()
        self.assertRedirects(response, reverse('lista_ninos'))
        self.assertFalse(nino.estado_matricula)

        lista = self.client.get(reverse('lista_ninos'))
        self.assertNotContains(lista, 'Luis Pérez')
        self.assertContains(lista, 'Ver matrículas inactivas')

        lista_inactivos = self.client.get(reverse('lista_ninos'), {'estado': 'inactivos'})
        self.assertContains(lista_inactivos, 'Luis Pérez')
        self.assertContains(lista_inactivos, 'Reactivar matrícula')

        response = self.client.post(reverse('cambiar_estado_nino', args=[nino.id]))
        nino.refresh_from_db()
        self.assertRedirects(response, reverse('lista_ninos'))
        self.assertTrue(nino.estado_matricula)

    def test_cuidadora_no_puede_consultar_ninos_ni_cambiar_su_estado(self):
        nino = Nino.objects.create(
            nombres='Luis',
            apellidos='Pérez',
            fecha_nacimiento='2020-01-15',
            sexo='M',
            estado_matricula=False,
        )
        cuidadora = get_user_model().objects.create_user(
            username='cuidadora',
            password='123456',
            rol='cuidadora',
            is_staff=False,
            is_superuser=False,
        )
        self.client.force_login(cuidadora)

        lista = self.client.get(reverse('lista_ninos'))
        self.assertRedirects(lista, reverse('asistencia_hoy'), fetch_redirect_response=False)

        response = self.client.post(reverse('cambiar_estado_nino', args=[nino.id]))
        nino.refresh_from_db()
        self.assertRedirects(response, reverse('asistencia_hoy'), fetch_redirect_response=False)
        self.assertFalse(nino.estado_matricula)

    def test_estado_usuario_se_cambia_solo_por_post_y_permite_reactivar(self):
        usuario = get_user_model().objects.create_user(
            username='cuidadora_inactiva',
            password='123456',
            rol='cuidadora',
            is_active=False,
            estado=False,
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse('cambiar_estado_usuario', args=[usuario.id]))
        usuario.refresh_from_db()
        self.assertRedirects(response, reverse('lista_usuarios'))
        self.assertFalse(usuario.estado)

        lista = self.client.get(reverse('lista_usuarios'))
        self.assertContains(lista, 'Reactivar')

        response = self.client.post(reverse('cambiar_estado_usuario', args=[usuario.id]))
        usuario.refresh_from_db()
        self.assertRedirects(response, reverse('lista_usuarios'))
        self.assertTrue(usuario.estado)
        self.assertTrue(usuario.is_active)

    def test_admin_puede_guardar_consultar_editar_y_eliminar_menu(self):
        self.client.force_login(self.user)
        fecha_menu = timezone.localdate().isoformat()

        response = self.client.post(
            reverse('crear_menu_diario'),
            {
                'fecha': fecha_menu,
                'tipo_comida': 'almuerzo',
                'descripcion': 'Arroz con pollo y ensalada',
            },
        )
        self.assertRedirects(response, f"{reverse('menu_diario')}?fecha={fecha_menu}")
        menu = MenuDiario.objects.get(fecha=fecha_menu, tipo_comida='almuerzo')
        self.assertEqual(menu.usuario_registro, self.user)

        consulta = self.client.get(reverse('menu_diario'), {'fecha': fecha_menu})
        self.assertContains(consulta, 'Arroz con pollo y ensalada')
        self.assertContains(consulta, 'Almuerzo')
        self.assertContains(consulta, 'Editar')

        response = self.client.post(
            reverse('editar_menu_diario', args=[menu.id]),
            {
                'fecha': fecha_menu,
                'tipo_comida': 'almuerzo',
                'descripcion': 'Arroz con pollo, ensalada y fruta',
            },
        )
        self.assertRedirects(response, f"{reverse('menu_diario')}?fecha={fecha_menu}")
        menu.refresh_from_db()
        self.assertEqual(menu.descripcion, 'Arroz con pollo, ensalada y fruta')

        response = self.client.post(reverse('eliminar_menu_diario', args=[menu.id]))
        self.assertRedirects(response, f"{reverse('menu_diario')}?fecha={fecha_menu}")
        self.assertFalse(MenuDiario.objects.filter(id=menu.id).exists())

    def test_cuidadora_no_puede_consultar_ni_modificar_menu(self):
        fecha_menu = timezone.localdate()
        MenuDiario.objects.create(
            fecha=fecha_menu,
            tipo_comida='desayuno',
            descripcion='Avena y fruta',
        )
        cuidadora = get_user_model().objects.create_user(
            username='cuidadora_menu',
            password='123456',
            rol='cuidadora',
            is_staff=False,
            is_superuser=False,
        )
        self.client.force_login(cuidadora)

        consulta = self.client.get(reverse('menu_diario'), {'fecha': fecha_menu.isoformat()})
        self.assertRedirects(consulta, reverse('asistencia_hoy'), fetch_redirect_response=False)

        response = self.client.post(
            reverse('crear_menu_diario'),
            {
                'fecha': fecha_menu.isoformat(),
                'tipo_comida': 'merienda',
                'descripcion': 'Yogur',
            },
        )
        self.assertRedirects(response, reverse('asistencia_hoy'), fetch_redirect_response=False)
        self.assertFalse(MenuDiario.objects.filter(tipo_comida='merienda').exists())

    def test_menu_rechaza_tipo_invalido_y_duplicado(self):
        self.client.force_login(self.user)
        fecha_menu = timezone.localdate().isoformat()

        response = self.client.post(
            reverse('crear_menu_diario'),
            {'fecha': fecha_menu, 'tipo_comida': 'cena', 'descripcion': 'Cena'},
        )
        self.assertRedirects(response, f"{reverse('menu_diario')}?fecha={fecha_menu}")
        self.assertFalse(MenuDiario.objects.exists())

        MenuDiario.objects.create(
            fecha=fecha_menu,
            tipo_comida='desayuno',
            descripcion='Pan y leche',
        )
        response = self.client.post(
            reverse('crear_menu_diario'),
            {
                'fecha': fecha_menu,
                'tipo_comida': 'desayuno',
                'descripcion': 'Otro desayuno',
            },
        )
        self.assertRedirects(response, f"{reverse('menu_diario')}?fecha={fecha_menu}")
        self.assertEqual(MenuDiario.objects.filter(fecha=fecha_menu).count(), 1)

    def test_crear_usuario_requiere_contraseña_de_minimo_8_caracteres(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('crear_usuario'),
            {
                'username': 'nuevo_usuario',
                'email': 'nuevo@example.com',
                'password': '12345',
                'rol': 'cuidadora',
                'telefono': '987654321',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(get_user_model().objects.filter(username='nuevo_usuario').exists())

    def test_crear_usuario_requiere_todos_los_campos(self):
        self.client.force_login(self.user)
        datos_validos = {
            'username': 'nuevo_usuario',
            'email': 'nuevo@example.com',
            'password': '12345678',
            'rol': 'cuidadora',
            'telefono': '987654321',
            'aula': str(self.aula.pk),
        }

        for campo in datos_validos:
            with self.subTest(campo=campo):
                datos = datos_validos.copy()
                datos[campo] = ''

                response = self.client.post(reverse('crear_usuario'), datos)

                self.assertRedirects(response, reverse('lista_usuarios'))
                self.assertFalse(
                    get_user_model().objects.filter(username='nuevo_usuario').exists()
                )

    def test_crear_usuario_rechaza_correo_y_rol_invalidos(self):
        self.client.force_login(self.user)
        datos = {
            'username': 'nuevo_usuario',
            'email': 'correo-invalido',
            'password': '12345678',
            'rol': 'cuidadora',
            'telefono': '987654321',
        }

        response_correo = self.client.post(reverse('crear_usuario'), datos)
        datos['email'] = 'nuevo@example.com'
        datos['rol'] = 'rol-invalido'
        response_rol = self.client.post(reverse('crear_usuario'), datos)

        self.assertRedirects(response_correo, reverse('lista_usuarios'))
        self.assertRedirects(response_rol, reverse('lista_usuarios'))
        self.assertFalse(get_user_model().objects.filter(username='nuevo_usuario').exists())

    def test_formulario_nuevo_usuario_marca_todos_los_campos_obligatorios(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('lista_usuarios'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="username" class="form-control" required')
        self.assertContains(response, 'name="email" class="form-control" required')
        self.assertContains(response, 'name="password" class="form-control" required minlength="8"')
        self.assertContains(response, 'name="rol" class="form-control" required')
        self.assertContains(response, 'name="aula" class="form-select" required')
        self.assertContains(response, 'name="telefono" class="form-control"')
        self.assertContains(response, 'pattern="[0-9]{9}"')
        self.assertContains(response, 'maxlength="9"')
        self.assertIn('slice(0, 9)" required>', response.content.decode())

    def test_crear_usuario_guarda_cuando_completa_todos_los_campos(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('crear_usuario'),
            {
                'username': 'nueva_cuidadora',
                'email': 'nueva@example.com',
                'password': '12345678',
                'rol': 'cuidadora',
                'telefono': '987654321',
                'aula': str(self.aula.pk),
            },
        )

        usuario = get_user_model().objects.get(username='nueva_cuidadora')
        self.assertRedirects(response, reverse('lista_usuarios'))
        self.assertEqual(usuario.email, 'nueva@example.com')
        self.assertEqual(usuario.telefono, '987654321')
        self.assertEqual(usuario.aula, self.aula)

    def test_lista_usuarios_muestra_aula_asignada(self):
        cuidadora = get_user_model().objects.create_user(
            username='cuidadora_aula',
            password='12345678',
            rol='cuidadora',
            aula=self.aula,
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse('lista_usuarios'))

        self.assertContains(response, cuidadora.username)
        self.assertContains(response, self.aula.nombre)
        self.assertContains(response, 'Aula asignada')

    def test_editar_usuario_actualiza_aula_asignada(self):
        otra_aula = Aula.objects.create(
            nombre='Aula 2',
            capacidad=10,
            descripcion='Segunda aula',
        )
        cuidadora = get_user_model().objects.create_user(
            username='cuidadora_editar',
            password='12345678',
            rol='cuidadora',
            aula=self.aula,
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('editar_usuario', args=[cuidadora.pk]),
            {
                'username': cuidadora.username,
                'email': 'cuidadora@example.com',
                'rol': 'cuidadora',
                'telefono': '987654321',
                'password': '12345678',
                'aula': str(otra_aula.pk),
            },
        )

        cuidadora.refresh_from_db()
        self.assertRedirects(response, reverse('lista_usuarios'))
        self.assertEqual(cuidadora.aula, otra_aula)

    def test_editar_usuario_rechaza_aula_invalida(self):
        cuidadora = get_user_model().objects.create_user(
            username='cuidadora_invalida',
            password='12345678',
            rol='cuidadora',
            aula=self.aula,
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('editar_usuario', args=[cuidadora.pk]),
            {
                'username': cuidadora.username,
                'email': 'cuidadora@example.com',
                'rol': 'cuidadora',
                'telefono': '987654321',
                'password': '12345678',
                'aula': 'no-es-un-id',
            },
        )

        cuidadora.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Selecciona un aula válida.')
        self.assertEqual(cuidadora.aula, self.aula)

    def test_editar_administrador_requiere_todos_los_campos_y_no_guarda_datos_invalidos(self):
        administrador = get_user_model().objects.create_user(
            username='admin_objetivo',
            password='12345678',
            email='anterior@example.com',
            rol='admin',
            telefono='123456789',
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('editar_usuario', args=[administrador.pk]),
            {
                'username': '',
                'email': '',
                'rol': '',
                'telefono': '',
                'password': '',
            },
        )

        administrador.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.context['form_errors']),
            {'username', 'email', 'rol', 'telefono', 'password'},
        )
        self.assertContains(response, 'Revisa los campos marcados:')
        self.assertContains(response, 'is-invalid')
        self.assertEqual(administrador.username, 'admin_objetivo')
        self.assertEqual(administrador.email, 'anterior@example.com')
        self.assertEqual(administrador.telefono, '123456789')

    def test_crear_usuario_rechaza_telefono_con_letras_o_mas_de_nueve_digitos(self):
        self.client.force_login(self.user)

        for username, telefono in [('usuario_letras', '12345abc'), ('usuario_largo', '1234567890')]:
            with self.subTest(telefono=telefono):
                self.client.post(
                    reverse('crear_usuario'),
                    {
                        'username': username,
                        'email': f'{username}@example.com',
                        'password': '12345678',
                        'rol': 'cuidadora',
                        'telefono': telefono,
                    },
                )
                self.assertFalse(get_user_model().objects.filter(username=username).exists())

    def test_editar_usuario_rechaza_telefono_con_letras_o_mas_de_nueve_digitos(self):
        self.client.force_login(self.user)

        for telefono in ['12345abc', '1234567890']:
            with self.subTest(telefono=telefono):
                response = self.client.post(
                    reverse('editar_usuario', args=[self.user.id]),
                    {
                        'username': self.user.username,
                        'email': 'admin@example.com',
                        'rol': self.user.rol,
                        'password': '12345678',
                        'aula': str(self.aula.pk),
                        'telefono': telefono,
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'El teléfono debe contener exactamente 9 dígitos numéricos.')
                self.assertIn('telefono', response.context['form_errors'])

        self.user.refresh_from_db()
        self.assertEqual(self.user.telefono, '')

    def test_formulario_gestion_usuarios_limita_telefono_a_nueve_digitos(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('lista_usuarios'))

        self.assertContains(response, 'maxlength="9"')
        self.assertContains(response, 'pattern="[0-9]{0,9}"')

    def test_gestion_usuarios_muestra_botones_de_editar_y_eliminar_solo_para_admin(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('lista_usuarios'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Editar')
        self.assertContains(response, 'Eliminar')

    def test_dashboard_muestra_aulas_predeterminadas_y_horario(self):
        from .views import ensure_default_aulas
        ensure_default_aulas()
        self.client.force_login(self.user)
        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Aula.objects.filter(nombre='Pollitos').exists())
        self.assertTrue(Aula.objects.filter(nombre='Jirafitas').exists())
        self.assertTrue(Aula.objects.filter(nombre='Abejitas').exists())
        self.assertContains(response, 'Lunes a viernes')
        self.assertContains(response, '8:00 a. m.')
        self.assertContains(response, '1:00 p. m.')

    def test_dashboard_muestra_asistencia_e_incidencias_agrupadas_por_salon(self):
        hoy = timezone.localdate()
        nino_ausente = Nino.objects.create(
            nombres='Luis',
            apellidos='Pérez',
            fecha_nacimiento='2020-01-15',
            sexo='M',
            aula=self.aula,
        )
        Asistencia.objects.create(nino=self.nino, fecha=hoy, estado='tardanza')
        Asistencia.objects.create(
            nino=nino_ausente,
            fecha=hoy,
            estado='ausente',
            motivo_ausencia='Resfrío',
        )
        incidencia = Incidencia.objects.create(
            nino=nino_ausente,
            tipo='enfermedad',
            fecha=hoy,
            descripcion='Presentó tos durante la mañana.',
        )

        self.client.force_login(self.user)
        response = self.client.get(reverse('dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['presentes'], 1)
        grupo = next(
            salon for salon in response.context['grupos_salones']
            if salon['id'] == f'aula-{self.aula.id}'
        )
        self.assertEqual(grupo['ninos'], [self.nino, nino_ausente])
        self.assertEqual([detalle['nino'] for detalle in grupo['presentes']], [self.nino])
        self.assertEqual([detalle['nino'] for detalle in grupo['ausentes']], [nino_ausente])
        self.assertEqual(grupo['incidencias'], [incidencia])
        self.assertContains(response, 'dashboard-stat-group-title')
        self.assertContains(response, 'data-bs-target="#dashboard-details-matriculados"')
        self.assertContains(response, 'data-bs-target="#dashboard-details-presentes"')
        self.assertContains(response, 'data-bs-target="#dashboard-details-ausentes"')
        self.assertContains(response, 'data-bs-target="#dashboard-details-incidencias"')
        self.assertContains(response, 'id="dashboard-details-matriculados"')
        self.assertContains(response, 'id="dashboard-details-presentes"')
        self.assertContains(response, 'id="dashboard-details-ausentes"')
        self.assertContains(response, 'id="dashboard-details-incidencias"')
        self.assertNotContains(response, 'id="dashboard-details"')
        self.assertContains(response, 'Presentes hoy')
        self.assertContains(response, 'Ausentes hoy')
        self.assertContains(response, 'Incidencias hoy')
        self.assertContains(response, 'dashboard-stat-list')
        self.assertContains(response, 'Luis Pérez')
        self.assertNotContains(response, 'dashboard-stat-item')
        self.assertNotContains(response, 'Presentó tos durante la mañana.')

    def test_aulas_predeterminadas_tienen_rango_de_edad(self):
        from .views import ensure_default_aulas

        ensure_default_aulas()

        self.assertEqual(Aula.objects.get(nombre='Pollitos').descripcion, '1 año')
        self.assertEqual(Aula.objects.get(nombre='Jirafitas').descripcion, '2 a 3 años')
        self.assertEqual(Aula.objects.get(nombre='Abejitas').descripcion, '2 a 3 años')

    @patch('core.management.commands.marcar_ausentes.timezone.localtime')
    def test_comando_marca_como_ausentes_a_quienes_no_tienen_asistencia_al_cierre(self, mock_localtime):
        hoy = datetime(2026, 10, 22).date()
        mock_localtime.return_value = timezone.make_aware(datetime.combine(hoy, time(13, 0)))
        otro_nino = Nino.objects.create(
            nombres='Luis',
            apellidos='Pérez',
            fecha_nacimiento='2020-01-15',
            sexo='M',
            aula=self.aula,
        )
        Asistencia.objects.create(nino=self.nino, fecha=hoy, estado='presente')
        salida = StringIO()

        call_command('marcar_ausentes', stdout=salida)

        ausencias = Asistencia.objects.get(nino=otro_nino, fecha=hoy)
        self.assertEqual(ausencias.estado, 'ausente')
        self.assertEqual(Asistencia.objects.get(nino=self.nino, fecha=hoy).estado, 'presente')
        self.assertIn('Se registraron 1 ausencias', salida.getvalue())

        call_command('marcar_ausentes', stdout=StringIO())
        self.assertEqual(Asistencia.objects.filter(nino=otro_nino, fecha=hoy).count(), 1)

    @patch('core.management.commands.marcar_ausentes.timezone.localtime')
    def test_comando_de_ausencias_no_se_ejecuta_antes_del_cierre(self, mock_localtime):
        hoy = datetime(2026, 10, 22).date()
        mock_localtime.return_value = timezone.make_aware(datetime.combine(hoy, time(12, 59)))

        with self.assertRaises(CommandError):
            call_command('marcar_ausentes')

        self.assertFalse(Asistencia.objects.filter(fecha=hoy).exists())

    def test_registrar_asistencia_rechaza_horas_fuera_del_horario(self):
        self.client.force_login(self.user)
        hoy = timezone.localdate()
        asistencia = Asistencia.objects.create(
            nino=self.nino,
            fecha=hoy,
            estado='ausente',
        )

        for hora in (time(7, 59), time(13, 0)):
            with self.subTest(hora=hora):
                ahora = timezone.make_aware(datetime.combine(hoy, hora))
                with patch('core.views.timezone.localtime', return_value=ahora):
                    response = self.client.post(
                        reverse('registrar_asistencia', args=[asistencia.pk]),
                        {'estado': 'presente'},
                    )

                self.assertRedirects(response, reverse('asistencia_hoy'))
                asistencia.refresh_from_db()
                self.assertEqual(asistencia.estado, 'ausente')
                self.assertIsNone(asistencia.usuario_registro)

    def test_registrar_asistencia_acepta_los_limites_del_horario(self):
        self.client.force_login(self.user)
        hoy = timezone.localdate()

        for hora in (time(8, 0), time(12, 59)):
            with self.subTest(hora=hora):
                asistencia = Asistencia.objects.create(
                    nino=Nino.objects.create(
                        nombres=f'Nino {hora.hour}-{hora.minute}',
                        apellidos='Prueba',
                        aula=self.aula,
                    ),
                    fecha=hoy,
                    estado='ausente',
                )
                ahora = timezone.make_aware(datetime.combine(hoy, hora))
                with patch('core.views.timezone.localtime', return_value=ahora):
                    response = self.client.post(
                        reverse('registrar_asistencia', args=[asistencia.pk]),
                        {'estado': 'presente'},
                    )

                self.assertRedirects(response, reverse('asistencia_hoy'))
                asistencia.refresh_from_db()
                self.assertEqual(asistencia.estado, 'presente')
                self.assertEqual(asistencia.hora_ingreso, hora)

    def test_boton_de_ingreso_se_deshabilita_fuera_del_horario(self):
        self.client.force_login(self.user)
        Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='ausente',
        )
        hora_cierre = timezone.make_aware(
            datetime.combine(timezone.localdate(), time(13, 0))
        )

        with patch('core.views.timezone.localtime', return_value=hora_cierre):
            response = self.client.get(reverse('asistencia_hoy'))

        self.assertContains(response, 'Ingreso')
        self.assertContains(response, 'disabled title="El ingreso solo se puede registrar')

    def test_registro_nino_muestra_rango_de_edad_en_el_select(self):
        from .views import ensure_default_aulas

        ensure_default_aulas()
        self.client.force_login(self.user)
        response = self.client.get(reverse('registrar_nino'))

        self.assertContains(response, 'Pollitos - 1 año')
        self.assertContains(response, 'Jirafitas - 2 a 3 años')
        self.assertContains(response, 'Abejitas - 2 a 3 años')

    def test_reporte_asistencia_generates_pdf(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('reporte_asistencia'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('attachment; filename="asistencia_', response['Content-Disposition'])
        self.assertGreaterEqual(response.content.count(b'/Subtype /Image'), 2)

    def test_reporte_incidencias_generates_pdf(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('reporte_incidencias'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('attachment; filename="incidencias_', response['Content-Disposition'])
        self.assertGreaterEqual(response.content.count(b'/Subtype /Image'), 2)

    def test_reporte_bitacora_generates_pdf(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('reporte_bitacora'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('attachment; filename="bitacora_', response['Content-Disposition'])
        self.assertGreaterEqual(response.content.count(b'/Subtype /Image'), 2)

    def test_reportes_operativos_usan_el_mes_seleccionado(self):
        self.client.force_login(self.user)
        parametros = {'mes': '9', 'anio': '2026'}

        for nombre, prefijo in (
            ('reporte_asistencia', 'asistencia_2026-09.pdf'),
            ('reporte_incidencias', 'incidencias_2026-09.pdf'),
            ('reporte_bitacora', 'bitacora_2026-09.pdf'),
        ):
            with self.subTest(reporte=nombre):
                response = self.client.get(reverse(nombre), parametros)

                self.assertEqual(response.status_code, 200)
                self.assertIn(prefijo, response['Content-Disposition'])

    def test_reportes_operativos_permiten_filtrar_por_alumno(self):
        self.client.force_login(self.user)
        parametros = {'nino': str(self.nino.pk)}

        for nombre, prefijo in (
            ('reporte_asistencia', 'asistencia_'),
            ('reporte_incidencias', 'incidencias_'),
            ('reporte_bitacora', 'bitacora_'),
        ):
            with self.subTest(reporte=nombre):
                response = self.client.get(reverse(nombre), parametros)

                self.assertEqual(response.status_code, 200)
                self.assertIn(
                    f'{prefijo}{timezone.localdate():%Y-%m}_alumno_{self.nino.pk}.pdf',
                    response['Content-Disposition'],
                )

    def test_pagina_de_reportes_muestra_selector_de_alumno_en_los_tres_reportes(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('generar_reportes'))

        self.assertEqual(response.status_code, 200)
        for selector in ('asistencia-nino', 'incidencias-nino', 'bitacora-nino'):
            with self.subTest(selector=selector):
                self.assertContains(response, f'id="{selector}"')
        self.assertContains(response, 'Todos los alumnos')

    def test_reportes_operativos_rechazan_un_alumno_invalido(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('reporte_asistencia'),
            {'nino': 'alumno-invalido'},
        )

        self.assertRedirects(response, reverse('generar_reportes'))

    def test_reporte_estudiantes_generates_monthly_detail_pdf(self):
        self.client.force_login(self.user)
        hoy = timezone.localdate()
        inicio_mes = hoy.replace(day=1)
        Asistencia.objects.create(
            nino=self.nino,
            fecha=inicio_mes,
            estado='presente',
            hora_ingreso=time(8, 0),
            usuario_registro=self.user,
        )
        Bitacora.objects.create(
            nino=self.nino,
            fecha=inicio_mes,
            alimentacion='Desayunó bien',
            descanso='Descansó',
            actividades='Pintura',
            higiene='Correcta',
            estado_animo='alegre',
        )
        Incidencia.objects.create(
            nino=self.nino,
            tipo='enfermedad',
            fecha=inicio_mes,
            descripcion='Se sintió indispuesto',
        )

        response = self.client.get(
            reverse('reporte_estudiantes'),
            {'nino': self.nino.id, 'mes': hoy.month, 'anio': hoy.year},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))
        self.assertIn(
            f'reporte_estudiante_{self.nino.id}_{hoy.year:04d}-{hoy.month:02d}.pdf',
            response['Content-Disposition'],
        )
        self.assertGreaterEqual(response.content.count(b'/Subtype /Image'), 2)

    def test_reporte_estudiantes_rechaza_mes_invalido(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('reporte_estudiantes'), {'mes': '13'})

        self.assertRedirects(response, reverse('generar_reportes'))

    def test_reporte_estudiantes_requiere_seleccionar_un_nino(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('reporte_estudiantes'),
            {'mes': timezone.localdate().month, 'anio': timezone.localdate().year},
        )

        self.assertRedirects(response, reverse('generar_reportes'))

    def test_formulario_reporte_estudiantes_exige_un_nino_especifico(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('generar_reportes'))

        self.assertContains(response, 'name="nino"')
        self.assertContains(response, 'required')
        self.assertContains(response, 'Selecciona un estudiante')
        self.assertContains(response, 'name="mes"')
        self.assertContains(response, 'name="anio"')
        self.assertEqual(response.content.decode().count('name="mes"'), 5)
        self.assertContains(response, 'Generar reporte mensual PDF')
        self.assertNotContains(response, 'Todos los estudiantes')

    def test_estadisticas_filtra_los_tres_graficos_por_rango_de_fechas(self):
        self.client.force_login(self.user)
        hoy = timezone.localdate()
        fecha_dentro = hoy - timedelta(days=5)
        fecha_fuera = hoy - timedelta(days=15)
        Asistencia.objects.create(nino=self.nino, fecha=fecha_dentro, estado='presente')
        Asistencia.objects.create(nino=self.nino, fecha=fecha_fuera, estado='ausente')
        Incidencia.objects.create(
            nino=self.nino,
            tipo='accidente',
            fecha=fecha_dentro,
            descripcion='Dentro del rango',
        )
        Incidencia.objects.create(
            nino=self.nino,
            tipo='enfermedad',
            fecha=fecha_fuera,
            descripcion='Fuera del rango',
        )
        Bitacora.objects.create(nino=self.nino, fecha=fecha_dentro, estado_animo='alegre')
        Bitacora.objects.create(nino=self.nino, fecha=fecha_fuera, estado_animo='cansado')

        response = self.client.get(
            reverse('estadisticas'),
            {'desde': fecha_dentro.isoformat(), 'hasta': hoy.isoformat()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total_asistencias'], 1)
        self.assertEqual(response.context['total_presentes'], 1)
        self.assertEqual(response.context['total_ausentes'], 0)
        self.assertEqual(response.context['total_incidencias'], 1)
        self.assertEqual(response.context['incidencias_por_tipo']['accidente'], 1)
        self.assertEqual(response.context['incidencias_por_tipo']['enfermedad'], 0)
        self.assertEqual(response.context['estados_animo']['alegre'], 1)
        self.assertEqual(response.context['estados_animo']['cansado'], 0)
        self.assertTrue(response.context['rango_personalizado'])
        self.assertContains(response, f'value="{fecha_dentro.isoformat()}"')
        self.assertContains(response, f'value="{hoy.isoformat()}"')
        rango_visible = f'{fecha_dentro.strftime("%d/%m/%Y")} – {hoy.strftime("%d/%m/%Y")}'
        self.assertEqual(response.content.decode().count(rango_visible), 3)

    def test_estadisticas_muestra_error_para_rango_invalido(self):
        self.client.force_login(self.user)
        hoy = timezone.localdate()
        desde = hoy.isoformat()
        hasta = (hoy - timedelta(days=1)).isoformat()

        response = self.client.get(reverse('estadisticas'), {'desde': desde, 'hasta': hasta})

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Selecciona un rango válido: indica ambas fechas y asegúrate de que &quot;Desde&quot; no sea posterior a &quot;Hasta&quot;.',
        )
        self.assertFalse(response.context['rango_personalizado'])

    def test_pagina_reportes_muestra_estado_de_descarga_sin_abrir_pestanas(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('generar_reportes'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="reporte-descarga-estado"')
        self.assertContains(response, 'data-pdf-download')
        self.assertContains(
            response,
            f'data-mes-actual="{timezone.localdate().month}" data-anio-actual="{timezone.localdate().year}"',
        )
        self.assertContains(response, 'opcion.disabled = anioSeleccionado === anioActual')
        self.assertNotContains(response, 'target="_blank"')
        self.assertContains(response, 'El PDF se descargó en la carpeta predeterminada del navegador')

    def test_finalizar_incidencia_updates_state(self):
        incidencia = self.nino.__class__
        self.client.force_login(self.user)
        self.client.post('/incidencias/registrar/', {
            'nino': self.nino.id,
            'tipo': 'comportamiento',
            'descripcion': 'Se peleó con un compañero',
            'accion_realizada': 'Se habló con él',
            'comunicacion_apoderado': 'on',
            'estado': 'pendiente',
        })
        inc = self.nino.incidencia_set.first()
        response = self.client.post(reverse('finalizar_incidencia', args=[inc.id]))

        inc.refresh_from_db()
        self.assertRedirects(response, reverse('lista_incidencias'))
        self.assertEqual(inc.estado, 'cerrado')

    def test_asistencia_registra_fecha_y_horas_automaticamente(self):
        asistencia = self.nino.asistencia_set.create(fecha='2026-09-10', estado='tardanza')
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('registrar_salida', args=[asistencia.id]),
            {'hora_salida': '12:15'},
        )
        asistencia.refresh_from_db()
        self.assertRedirects(response, reverse('asistencia_hoy'))
        self.assertIsNone(asistencia.hora_salida)

        hora_ingreso_servidor = timezone.make_aware(
            datetime(2026, 9, 10, 9, 30, 15),
            timezone.get_current_timezone(),
        )

        with patch('core.views.timezone.localtime', return_value=hora_ingreso_servidor):
            response = self.client.post(
                reverse('registrar_asistencia', args=[asistencia.id]),
                {
                    'estado': 'tardanza',
                    'hora_ingreso': '00:00',
                    'motivo_ausencia': '',
                },
            )

        asistencia.refresh_from_db()
        self.assertRedirects(response, reverse('asistencia_hoy'))
        self.assertEqual(str(asistencia.fecha), '2026-09-10')
        self.assertEqual(str(asistencia.hora_ingreso), '09:30:15')
        self.assertEqual(asistencia.fecha_hora_ingreso, hora_ingreso_servidor)
        self.assertEqual(asistencia.estado, 'tardanza')

        hora_salida_servidor = timezone.make_aware(
            datetime(2026, 9, 11, 0, 15, 45),
            timezone.get_current_timezone(),
        )
        with patch('core.views.timezone.localtime', return_value=hora_salida_servidor):
            response = self.client.post(
                reverse('registrar_salida', args=[asistencia.id]),
                {'hora_salida': '23:59'},
            )

        asistencia.refresh_from_db()
        self.assertRedirects(response, reverse('asistencia_hoy'))
        self.assertEqual(str(asistencia.hora_salida), '00:15:45')
        self.assertEqual(asistencia.fecha_hora_salida, hora_salida_servidor)

        with patch('core.views.timezone.localtime', return_value=hora_ingreso_servidor):
            self.client.post(
                reverse('registrar_asistencia', args=[asistencia.id]),
                {'estado': 'tardanza', 'hora_ingreso': '15:00'},
            )
        with patch('core.views.timezone.localtime', return_value=hora_salida_servidor):
            self.client.post(
                reverse('registrar_salida', args=[asistencia.id]),
                {'hora_salida': '16:00'},
            )

        asistencia.refresh_from_db()
        self.assertEqual(str(asistencia.hora_ingreso), '09:30:15')
        self.assertEqual(str(asistencia.hora_salida), '00:15:45')
        self.assertEqual(asistencia.fecha_hora_ingreso, hora_ingreso_servidor)
        self.assertEqual(asistencia.fecha_hora_salida, hora_salida_servidor)

    def test_formulario_asistencia_no_permite_ingresar_horas_manualmente(self):
        self.client.force_login(self.user)
        Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='presente',
            hora_ingreso=time(9, 30, 15),
            hora_salida=time(15, 45, 30),
        )

        response = self.client.get(reverse('asistencia_hoy'))

        self.assertContains(response, 'La fecha y hora de ingreso se registran automáticamente')
        self.assertContains(response, '09:30 AM')
        self.assertContains(response, '03:45 PM')
        self.assertNotContains(response, '09:30:15')
        self.assertNotContains(response, '15:45:30')
        self.assertContains(response, timezone.localdate().strftime('%d/%m/%Y'))
        self.assertNotContains(response, 'name="hora_ingreso"')
        self.assertNotContains(response, 'name="hora_salida"')
        self.assertNotContains(response, 'type="time"')

    def test_formulario_ingreso_solo_muestra_motivo_para_tardanza(self):
        self.client.force_login(self.user)
        asistencia_presente = Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='presente',
        )
        otro_nino = Nino.objects.create(
            nombres='Luis',
            apellidos='Pérez',
            fecha_nacimiento='2020-01-15',
            sexo='M',
        )
        asistencia_tardanza = Asistencia.objects.create(
            nino=otro_nino,
            fecha=timezone.localdate(),
            estado='tardanza',
        )

        response = self.client.get(reverse('asistencia_hoy'))

        self.assertContains(
            response,
            f'id="motivoTardanza{asistencia_presente.pk}" class="mb-3" hidden>',
        )
        self.assertContains(
            response,
            f'id="motivoTardanza{asistencia_tardanza.pk}" class="mb-3" >',
        )
        self.assertContains(response, 'Motivo de tardanza (opcional)')
        self.assertContains(response, "estado.value === 'tardanza'")
        self.assertContains(response, 'campoMotivo.disabled = !esTardanza')

    def test_lista_asistencia_muestra_comentario_de_tardanza(self):
        self.client.force_login(self.user)
        Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='tardanza',
            motivo_ausencia='Llegó tarde por tráfico',
        )

        response = self.client.get(reverse('asistencia_hoy'))

        self.assertContains(response, 'Comentario de tardanza')
        self.assertContains(response, 'Llegó tarde por tráfico')

    def test_lista_asistencia_indica_cuando_tardanza_no_tiene_comentario(self):
        self.client.force_login(self.user)
        Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='tardanza',
        )

        response = self.client.get(reverse('asistencia_hoy'))

        self.assertContains(response, 'Sin comentario')

    def test_bitacora_desayuno_muestra_y_guarda_menu_del_dia_seleccionado(self):
        hoy = timezone.localdate()
        menu = MenuDiario.objects.create(
            fecha=hoy,
            tipo_comida='desayuno',
            descripcion='Avena con fruta y leche',
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse('bitacora_hoy'))

        self.assertContains(response, 'Registrar')
        self.assertTrue(Bitacora.objects.filter(nino=self.nino, fecha=hoy).exists())
        self.assertContains(response, 'Refrigerio')
        self.assertContains(response, 'Comió 30 % de la porción')
        self.assertContains(response, 'Comió 50 % de la porción')
        self.assertContains(response, 'Comió al 100 %')
        self.assertContains(response, 'name="desayuno"')
        self.assertContains(response, 'name="descanso_otro"')
        self.assertContains(response, f'value="{menu.id}"')
        self.assertContains(response, 'Avena con fruta y leche')

        bitacora = self.nino.bitacora_set.get(fecha=hoy)
        response = self.client.post(
            reverse('registrar_bitacora', args=[bitacora.id]),
            {
                'menu_desayuno': str(menu.id),
                'descanso': [
                    'Durmió durante toda la siesta',
                    'Se despertó antes de terminar la siesta',
                ],
                'actividades': 'Pintura',
                'higiene': 'Manos limpias',
                'estado_animo': 'alegre',
                'observaciones': '',
            },
        )

        bitacora.refresh_from_db()
        self.assertRedirects(response, reverse('bitacora_hoy'))
        self.assertEqual(bitacora.alimentacion, menu.descripcion)
        self.assertEqual(
            bitacora.descanso,
            'Durmió durante toda la siesta\nSe despertó antes de terminar la siesta',
        )

    def test_bitacora_desayuno_guarda_varias_porciones_seleccionadas(self):
        self.client.force_login(self.user)
        bitacora = self.nino.bitacora_set.create(fecha=timezone.localdate())

        response = self.client.post(
            reverse('registrar_bitacora', args=[bitacora.id]),
            {
                'desayuno': ['Comió 30 % de la porción', 'Comió 50 % de la porción'],
                'actividades': '',
                'higiene': '',
                'estado_animo': '',
                'observaciones': '',
            },
        )

        bitacora.refresh_from_db()
        self.assertRedirects(response, reverse('bitacora_hoy'))
        self.assertEqual(
            bitacora.alimentacion,
            'Comió 30 % de la porción\nComió 50 % de la porción',
        )

    def test_bitacora_desayuno_rechaza_opcion_invalida(self):
        self.client.force_login(self.user)
        bitacora = self.nino.bitacora_set.create(
            fecha=timezone.localdate(),
            alimentacion='Avena con fruta',
        )

        response = self.client.post(
            reverse('registrar_bitacora', args=[bitacora.id]),
            {'desayuno': ['Una opción no disponible']},
        )

        bitacora.refresh_from_db()
        self.assertRedirects(response, reverse('bitacora_hoy'))
        self.assertEqual(bitacora.alimentacion, 'Avena con fruta')

    def test_bitacora_descanso_guarda_opcion_personalizada_editable(self):
        self.client.force_login(self.user)
        bitacora = self.nino.bitacora_set.create(fecha=timezone.localdate())

        response = self.client.post(
            reverse('registrar_bitacora', args=[bitacora.id]),
            {
                'descanso': ['No durmió'],
                'descanso_otro_activar': 'on',
                'descanso_otro': 'Durmió después del almuerzo',
            },
        )

        bitacora.refresh_from_db()
        self.assertRedirects(response, reverse('bitacora_hoy'))
        self.assertEqual(
            bitacora.descanso,
            'No durmió\nDurmió después del almuerzo',
        )

    def test_bitacora_descanso_muestra_cuatro_opciones_y_permite_seleccionar_varias(self):
        hoy = timezone.localdate()
        bitacora = Bitacora.objects.create(
            nino=self.nino,
            fecha=hoy,
            descanso='No durmió',
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse('bitacora_hoy'))

        self.assertContains(response, 'Selecciona una o varias opciones:')
        for opcion in [
            'Durmió durante toda la siesta',
            'Durmió parte de la siesta',
            'No durmió',
            'Se despertó antes de terminar la siesta',
        ]:
            self.assertContains(response, opcion)
        self.assertContains(response, 'value="No durmió" checked')

        response = self.client.post(
            reverse('registrar_bitacora', args=[bitacora.id]),
            {
                'descanso': ['Durmió parte de la siesta', 'No durmió'],
                'actividades': '',
                'higiene': '',
                'estado_animo': '',
                'observaciones': '',
            },
        )

        bitacora.refresh_from_db()
        self.assertRedirects(response, reverse('bitacora_hoy'))
        self.assertEqual(bitacora.descanso, 'Durmió parte de la siesta\nNo durmió')

    def test_bitacora_descanso_rechaza_opcion_no_disponible(self):
        self.client.force_login(self.user)
        bitacora = Bitacora.objects.create(nino=self.nino, fecha=timezone.localdate())

        response = self.client.post(
            reverse('registrar_bitacora', args=[bitacora.id]),
            {'descanso': 'Opción inventada'},
        )

        bitacora.refresh_from_db()
        self.assertRedirects(response, reverse('bitacora_hoy'))
        self.assertEqual(bitacora.descanso, '')

    def test_bitacora_rechaza_menu_de_otra_fecha_o_tipo(self):
        hoy = timezone.localdate()
        menu_almuerzo = MenuDiario.objects.create(
            fecha=hoy,
            tipo_comida='almuerzo',
            descripcion='Sopa y arroz',
        )
        self.client.force_login(self.user)
        bitacora = self.nino.bitacora_set.create(fecha=hoy, alimentacion='Desayuno previo')

        response = self.client.post(
            reverse('registrar_bitacora', args=[bitacora.id]),
            {
                'menu_desayuno': str(menu_almuerzo.id),
                'descanso': 'No debe actualizar',
            },
        )

        bitacora.refresh_from_db()
        self.assertRedirects(response, reverse('bitacora_hoy'))
        self.assertEqual(bitacora.alimentacion, 'Desayuno previo')
        self.assertEqual(bitacora.descanso, '')

    def test_bitacora_filtra_por_periodo_nino_aula_y_estado_de_animo(self):
        hoy = timezone.localdate()
        ayer = hoy - timedelta(days=1)
        otra_aula = Aula.objects.create(nombre='Aula 2', capacidad=10)
        otro_nino = Nino.objects.create(
            nombres='Luis',
            apellidos='Pérez',
            fecha_nacimiento='2020-01-15',
            sexo='M',
            aula=otra_aula,
        )
        Bitacora.objects.create(
            nino=self.nino,
            fecha=ayer,
            estado_animo='alegre',
            observaciones='Registro que coincide',
        )
        Bitacora.objects.create(
            nino=self.nino,
            fecha=hoy,
            estado_animo='cansado',
            observaciones='Otro ánimo',
        )
        Bitacora.objects.create(
            nino=otro_nino,
            fecha=ayer,
            estado_animo='alegre',
            observaciones='Otro niño y aula',
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('bitacora_hoy'),
            {
                'fecha_desde': ayer.isoformat(),
                'fecha_hasta': hoy.isoformat(),
                'nino': self.nino.id,
                'aula': self.aula.id,
                'estado_animo': 'alegre',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Registro que coincide')
        self.assertNotContains(response, 'Otro ánimo')
        self.assertNotContains(response, 'Otro niño y aula')
        self.assertEqual(response.context['bitacoras'].count(), 1)

    def test_limpiar_filtros_bitacora_los_reinicia_para_admin_y_cuidadora(self):
        hoy = timezone.localdate()
        ayer = hoy - timedelta(days=1)
        Bitacora.objects.create(nino=self.nino, fecha=ayer, estado_animo='alegre')
        Bitacora.objects.create(nino=self.nino, fecha=hoy, estado_animo='cansado')
        cuidadora = get_user_model().objects.create_user(
            username='cuidadora_limpiar_bitacora',
            password='123456',
            rol='cuidadora',
            aula=self.aula,
        )
        parametros = {
            'limpiar': '1',
            'fecha_desde': hoy.isoformat(),
            'fecha_hasta': hoy.isoformat(),
            'nino': str(self.nino.id),
            'aula': str(self.aula.id),
            'estado_animo': 'alegre',
        }

        for usuario in (self.user, cuidadora):
            with self.subTest(usuario=usuario.username):
                self.client.force_login(usuario)
                response = self.client.get(reverse('bitacora_hoy'), parametros)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['bitacoras'].count(), 2)
                self.assertEqual(
                    response.context['filtros'],
                    {
                        'fecha_desde': '',
                        'fecha_hasta': '',
                        'nino': '',
                        'aula': '',
                        'estado_animo': '',
                    },
                )
                self.assertContains(response, f'href="{reverse("bitacora_hoy")}?limpiar=1"')
                self.assertContains(response, 'id="fechaDesde" name="fecha_desde" class="form-control" value=""')
                self.assertContains(response, 'id="fechaHasta" name="fecha_hasta" class="form-control" value=""')

    def test_bitacora_periodo_invalido_muestra_error_y_vuelve_a_hoy(self):
        hoy = timezone.localdate()
        manana = hoy + timedelta(days=1)
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('bitacora_hoy'),
            {'fecha_desde': manana.isoformat(), 'fecha_hasta': hoy.isoformat()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'La fecha inicial no puede ser posterior a la fecha final.')
        self.assertEqual(response.context['filtros']['fecha_desde'], hoy.isoformat())
        self.assertEqual(response.context['filtros']['fecha_hasta'], hoy.isoformat())

    def test_entrega_exitosa_cuando_el_personal_confirma_el_dni(self):
        apoderado = Apoderado.objects.create(
            nino=self.nino,
            nombres='Carlos García',
            parentesco='padre',
            documento='12345678',
            telefono='999999999',
        )
        asistencia = Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='presente',
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('registrar_entrega', args=[self.nino.id]),
            {
                'accion': 'aceptar',
                'responsable_tipo': 'apoderado',
                'responsable_id': apoderado.pk,
            },
        )

        self.assertRedirects(response, reverse('entrega_segura'))
        entrega = RegistroEntrega.objects.get(nino=self.nino)
        self.assertEqual(entrega.apoderado, apoderado)
        self.assertEqual(entrega.documento_verificado, '12345678')
        asistencia.refresh_from_db()
        self.assertIsNotNone(asistencia.hora_salida)
        self.assertIsNotNone(asistencia.fecha_hora_salida)

    def test_entrega_rechazada_cuando_dni_no_coincide(self):
        apoderado = Apoderado.objects.create(
            nino=self.nino,
            nombres='Carlos García',
            parentesco='padre',
            documento='12345678',
            telefono='999999999',
        )
        asistencia = Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='presente',
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('registrar_entrega', args=[self.nino.id]),
            {
                'accion': 'no_coincide',
                'responsable_tipo': 'apoderado',
                'responsable_id': apoderado.pk,
            },
            follow=True,
        )

        self.assertFalse(RegistroEntrega.objects.filter(nino=self.nino).exists())
        self.assertContains(response, 'El DNI no coincide')
        asistencia.refresh_from_db()
        self.assertIsNone(asistencia.hora_salida)
        self.assertIsNone(asistencia.fecha_hora_salida)

    def test_entrega_no_acepta_responsable_de_otro_nino(self):
        otro_nino = Nino.objects.create(
            nombres='Luis',
            apellidos='Pérez',
            fecha_nacimiento='2020-01-15',
            sexo='M',
            aula=self.aula,
        )
        apoderado_ajeno = Apoderado.objects.create(
            nino=otro_nino,
            nombres='Carlos García',
            parentesco='padre',
            documento='12345678',
            telefono='999999999',
        )
        asistencia = Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='presente',
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('registrar_entrega', args=[self.nino.id]),
            {
                'accion': 'aceptar',
                'responsable_tipo': 'apoderado',
                'responsable_id': apoderado_ajeno.pk,
            },
            follow=True,
        )

        self.assertContains(response, 'no está autorizado para este niño')
        self.assertFalse(RegistroEntrega.objects.filter(nino=self.nino).exists())
        asistencia.refresh_from_db()
        self.assertIsNone(asistencia.hora_salida)
        self.assertIsNone(asistencia.fecha_hora_salida)

    def test_entrega_no_se_acepta_si_el_dni_registrado_no_es_valido(self):
        apoderado = Apoderado.objects.create(
            nino=self.nino,
            nombres='Carlos García',
            parentesco='padre',
            documento='123',
            telefono='999999999',
        )
        asistencia = Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='presente',
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('registrar_entrega', args=[self.nino.id]),
            {
                'accion': 'aceptar',
                'responsable_tipo': 'apoderado',
                'responsable_id': apoderado.pk,
            },
            follow=True,
        )

        self.assertContains(response, 'no tiene un DNI válido registrado')
        self.assertFalse(RegistroEntrega.objects.filter(nino=self.nino).exists())
        asistencia.refresh_from_db()
        self.assertIsNone(asistencia.hora_salida)
        self.assertIsNone(asistencia.fecha_hora_salida)

    def test_entrega_segura_muestra_dnis_y_dos_acciones_sin_campo_de_entrada(self):
        Apoderado.objects.create(
            nino=self.nino,
            nombres='Carlos García',
            parentesco='padre',
            documento='12345678',
            telefono='999999999',
        )
        self.client.force_login(self.user)
        Asistencia.objects.create(nino=self.nino, fecha=timezone.localdate(), estado='presente')

        response = self.client.get(reverse('entrega_segura'))

        self.assertContains(response, 'Carlos García')
        self.assertContains(response, 'DNI 12345678')
        self.assertContains(response, 'Aceptar entrega')
        self.assertContains(response, 'No coincide DNI')
        self.assertNotContains(response, 'name="documento"')

    def test_entrega_segura_desactiva_aceptacion_si_el_dni_registrado_es_invalido(self):
        Apoderado.objects.create(
            nino=self.nino,
            nombres='Carlos García',
            parentesco='padre',
            documento='123',
            telefono='999999999',
        )
        self.client.force_login(self.user)
        Asistencia.objects.create(nino=self.nino, fecha=timezone.localdate(), estado='presente')

        response = self.client.get(reverse('entrega_segura'))

        self.assertContains(response, 'Aceptar entrega')
        self.assertContains(response, 'No coincide DNI')
        self.assertContains(response, 'DNI registrado no es válido')
        self.assertContains(response, 'Aceptar entrega</button>')
        self.assertNotContains(response, 'value="aceptar"')

    def test_no_permite_dos_entregas_el_mismo_dia(self):
        apoderado = Apoderado.objects.create(
            nino=self.nino,
            nombres='Carlos García',
            parentesco='padre',
            documento='12345678',
            telefono='999999999',
        )
        Asistencia.objects.create(
            nino=self.nino,
            fecha=timezone.localdate(),
            estado='presente',
        )
        RegistroEntrega.objects.create(
            nino=self.nino,
            nombre_persona='Carlos García',
            documento_verificado='12345678',
            fecha=timezone.localdate(),
            usuario_verifica=self.user,
        )
        self.client.force_login(self.user)

        self.client.post(
            reverse('registrar_entrega', args=[self.nino.id]),
            {
                'accion': 'aceptar',
                'responsable_tipo': 'apoderado',
                'responsable_id': apoderado.pk,
            },
        )

        self.assertEqual(RegistroEntrega.objects.filter(nino=self.nino).count(), 1)

    def test_registrar_nino_rechaza_fecha_nacimiento_mayor_a_cinco_anos(self):
        self.client.force_login(self.user)
        fecha_limite = (timezone.localdate().replace(year=timezone.localdate().year - 6)).isoformat()

        response = self.client.post(
            reverse('registrar_nino'),
            {
                **self.datos_nino_validos(),
                'nombres': 'Nino',
                'apellidos': 'Mayor',
                'fecha_nacimiento': fecha_limite,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'La edad del niño no puede superar los 5 años.')
        self.assertContains(response, 'required-field-warning')
        self.assertFalse(Nino.objects.filter(nombres='Nino', apellidos='Mayor').exists())

    def test_editar_nino_rechaza_fecha_nacimiento_mayor_a_cinco_anos(self):
        self.client.force_login(self.user)
        fecha_limite = (timezone.localdate().replace(year=timezone.localdate().year - 6)).isoformat()

        response = self.client.post(
            reverse('editar_nino', args=[self.nino.id]),
            {
                'nombres': 'Nombre que no debe guardarse',
                'apellidos': 'García',
                'fecha_nacimiento': fecha_limite,
                'sexo': 'F',
            },
        )

        self.nino.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'La edad del niño no puede superar los 5 años.')
        self.assertContains(response, 'required-field-warning')
        self.assertEqual(self.nino.nombres, 'Ana')
