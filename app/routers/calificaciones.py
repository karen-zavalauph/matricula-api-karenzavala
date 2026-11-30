from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.database import conexion_lectura, transaccion
from app.helpers import filas_a_lista, obtener_o_404
from app.schemas import (
    CalificacionEntrada,
    CalificacionRespuesta,
    MensajeRespuesta,
)
from app.routers.auth import obtener_usuario_actual, requiere_roles

router = APIRouter(
    prefix="/calificaciones",
    tags=["Calificaciones"],
    dependencies=[Depends(requiere_roles("ADMIN", "DOCENTE"))],
)


def _respuesta_calificacion(fila) -> dict:
    datos = dict(fila)
    datos["resultado"] = "APROBADA" if datos["nota_final"] >= 65 else "REPROBADA"
    return datos

def _verificar_acceso_docente(conexion, usuario: dict, matricula_id: int):
    if usuario["rol"] != "DOCENTE":
        return

    docente_id = usuario.get("docente_id")

    if docente_id is None:
        raise HTTPException(
            status_code=403,
            detail="La cuenta docente no está vinculada a un docente.",
        )

    acceso = conexion.execute(
        """
        SELECT 1
        FROM matriculas m
        JOIN secciones s ON s.id = m.seccion_id
        WHERE m.id = ? AND s.docente_id = ?
        """,
        (matricula_id, docente_id),
    ).fetchone()

    if acceso is None:
        raise HTTPException(
            status_code=403,
            detail="Solo puedes calificar estudiantes de tus propias secciones.",
        )


@router.get("", response_model=list[CalificacionRespuesta])
def listar_calificaciones(
    seccion_id: int | None = Query(default=None, gt=0),
    usuario: dict = Depends(obtener_usuario_actual),
):
    filtros = []
    parametros: list[object] = []

    if seccion_id is not None:
        filtros.append("m.seccion_id = ?")
        parametros.append(seccion_id)

    if usuario["rol"] == "DOCENTE":
        docente_id = usuario.get("docente_id")

        if docente_id is None:
            raise HTTPException(
                status_code=403,
                detail="La cuenta docente no está vinculada a un docente.",
            )

        filtros.append("s.docente_id = ?")
        parametros.append(docente_id)

    where = f"WHERE {' AND '.join(filtros)}" if filtros else ""

    with conexion_lectura() as conexion:
        filas = conexion.execute(
            f"""
            SELECT
                c.id,
                c.matricula_id,
                c.primer_parcial,
                c.segundo_parcial,
                c.tercer_parcial,
                c.nota_final,
                c.observacion
            FROM calificaciones c
            JOIN matriculas m ON m.id = c.matricula_id
            JOIN secciones s ON s.id = m.seccion_id
            {where}
            ORDER BY c.id
            """,
            parametros,
        ).fetchall()

    return [_respuesta_calificacion(fila) for fila in filas]




@router.get("/matriculas-disponibles")
def listar_matriculas_para_calificar(
    usuario: dict = Depends(obtener_usuario_actual),
):
    filtros = ["m.estado <> 'CANCELADA'"]
    parametros: list[object] = []

    if usuario["rol"] == "DOCENTE":
        docente_id = usuario.get("docente_id")

        if docente_id is None:
            raise HTTPException(
                status_code=403,
                detail="La cuenta docente no está vinculada a un docente.",
            )

        filtros.append("s.docente_id = ?")
        parametros.append(docente_id)

    where = " AND ".join(filtros)

    with conexion_lectura() as conexion:
        filas = conexion.execute(
            f"""
            SELECT
                m.id,
                e.cuenta AS estudiante_cuenta,
                e.nombres || ' ' || e.apellidos AS estudiante_nombre,
                m.seccion_id,
                a.codigo AS asignatura_codigo,
                a.nombre AS asignatura_nombre,
                s.codigo AS seccion_codigo,
                p.anio || '-' || p.numero AS periodo_nombre,
                m.fecha_matricula,
                m.estado
            FROM matriculas m
            JOIN estudiantes e ON e.id = m.estudiante_id
            JOIN secciones s ON s.id = m.seccion_id
            JOIN asignaturas a ON a.id = s.asignatura_id
            JOIN periodos p ON p.id = s.periodo_id
            WHERE {where}
            ORDER BY p.anio DESC, p.numero DESC, e.apellidos, e.nombres
            """,
            parametros,
        ).fetchall()

    return filas_a_lista(filas)


@router.get(
    "/matricula/{matricula_id}",
    response_model=CalificacionRespuesta,
)
def obtener_calificacion(
    matricula_id: int,
    usuario: dict = Depends(obtener_usuario_actual),
):
    with conexion_lectura() as conexion:
        _verificar_acceso_docente(conexion, usuario, matricula_id)

        fila = conexion.execute(
            "SELECT * FROM calificaciones WHERE matricula_id = ?",
            (matricula_id,),
        ).fetchone()

    if fila is None:
        raise HTTPException(
            status_code=404,
            detail="La matrícula todavía no tiene calificaciones.",
        )

    return _respuesta_calificacion(fila)




@router.put(
    "/matricula/{matricula_id}",
    response_model=CalificacionRespuesta,
    status_code=status.HTTP_200_OK,
)
def guardar_calificacion(
    matricula_id: int,
    datos: CalificacionEntrada,
    usuario: dict = Depends(obtener_usuario_actual),
):
    nota_final = round(
        (datos.primer_parcial + datos.segundo_parcial + datos.tercer_parcial) / 3,
        2,
    )
    resultado = "APROBADA" if nota_final >= 65 else "REPROBADA"

    with transaccion() as conexion:
        matricula = obtener_o_404(
            conexion, "matriculas", matricula_id, "Matrícula"
        )
        _verificar_acceso_docente(conexion, usuario, matricula_id)
        if matricula["estado"] == "CANCELADA":
            raise HTTPException(409, "No se puede calificar una matrícula cancelada")

        existente = conexion.execute(
            "SELECT id FROM calificaciones WHERE matricula_id = ?", (matricula_id,)
        ).fetchone()
        if existente:
            conexion.execute(
                """
                UPDATE calificaciones
                SET primer_parcial = ?, segundo_parcial = ?, tercer_parcial = ?,
                    nota_final = ?, observacion = ?,
                    actualizado_en = CURRENT_TIMESTAMP
                WHERE matricula_id = ?
                """,
                (
                    datos.primer_parcial,
                    datos.segundo_parcial,
                    datos.tercer_parcial,
                    nota_final,
                    datos.observacion,
                    matricula_id,
                ),
            )
        else:
            conexion.execute(
                """
                INSERT INTO calificaciones
                    (matricula_id, primer_parcial, segundo_parcial,
                     tercer_parcial, nota_final, observacion)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    matricula_id,
                    datos.primer_parcial,
                    datos.segundo_parcial,
                    datos.tercer_parcial,
                    nota_final,
                    datos.observacion,
                ),
            )

        conexion.execute(
            "UPDATE matriculas SET estado = ? WHERE id = ?",
            (resultado, matricula_id),
        )
        fila = conexion.execute(
            "SELECT * FROM calificaciones WHERE matricula_id = ?", (matricula_id,)
        ).fetchone()
        return _respuesta_calificacion(fila)


@router.delete("/matricula/{matricula_id}", response_model=MensajeRespuesta)
def eliminar_calificacion(
    matricula_id: int,
    usuario: dict = Depends(obtener_usuario_actual),
):
    with transaccion() as conexion:
        obtener_o_404(conexion, "matriculas", matricula_id, "Matrícula")
        _verificar_acceso_docente(conexion, usuario, matricula_id)
        cursor = conexion.execute(
            "DELETE FROM calificaciones WHERE matricula_id = ?", (matricula_id,)
        )
        if cursor.rowcount == 0:
            raise HTTPException(404, "La matrícula no tenía calificaciones")
        conexion.execute(
            "UPDATE matriculas SET estado = 'MATRICULADA' WHERE id = ?",
            (matricula_id,),
        )
    return {"mensaje": "Calificación eliminada y matrícula reabierta"}

