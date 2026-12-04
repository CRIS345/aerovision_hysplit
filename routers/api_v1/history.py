import logging
from pathlib import Path
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import FileResponse, JSONResponse

from core.config import settings
from models.schemas import RenameHistoryRequest
from services.history_service import history_service

router = APIRouter(prefix="/history", tags=["Historial de Consultas"])
logger = logging.getLogger(__name__)


@router.get(
    "",
    summary="Listar historial de simulaciones",
    response_description="Lista paginada de simulaciones guardadas (más recientes primero)"
)
async def list_simulations(
    skip: int = Query(0, ge=0, description="Número de registros a omitir"),
    limit: int = Query(50, ge=1, le=200, description="Cantidad máxima de registros a retornar"),
    tipo: Optional[str] = Query(None, description="Filtrar por tipo: 'trayectoria' o 'dispersion'")
):
    try:
        items = await history_service.list_history(skip=skip, limit=limit, tipo=tipo)
        return {
            "status": "success",
            "total": len(items),
            "skip": skip,
            "limit": limit,
            "data": items
        }
    except Exception as e:
        logger.error(f"Error listando historial: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error consultando historial en MongoDB: {str(e)}"
        )


@router.get(
    "/{identifier}",
    summary="Obtener detalle y GeoJSON de una simulación guardada para recargar en el mapa"
)
async def get_simulation_detail(identifier: str):
    """
    Retorna el documento completo de la consulta (incluyendo su FeatureCollection GeoJSON)
    para que la interfaz vuelva a dibujar la trayectoria o pluma en el mapa.
    """
    try:
        doc = await history_service.get_history_item(identifier)
        if not doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No se encontró la simulación '{identifier}' en el historial."
            )
        return {
            "status": "success",
            "data": doc
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error obteniendo detalle de {identifier}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error consultando detalle en MongoDB: {str(e)}"
        )


@router.patch(
    "/{identifier}/rename",
    summary="Renombrar una consulta en el historial y actualizar archivos asociados"
)
async def rename_simulation(identifier: str, req: RenameHistoryRequest):
    """
    Renombra la consulta a la convención 'ddmmaa_nombreElegidoporCliente'.
    Renombra físicamente los archivos en disco (.kmz, .zip, .geojson) y actualiza MongoDB.
    """
    try:
        updated = await history_service.rename_history_item(identifier, req.nuevo_nombre)
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No se encontró la simulación '{identifier}' para renombrar."
            )
        return {
            "status": "success",
            "message": f"Consulta renombrada exitosamente a '{updated['nombre_base']}'",
            "data": updated
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error renombrando {identifier}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error renombrando simulación: {str(e)}"
        )


@router.delete(
    "/{identifier}",
    summary="Eliminar una consulta del historial"
)
async def delete_simulation(
    identifier: str,
    delete_files: bool = Query(True, description="Si es True, elimina también los archivos físicos asociados en el servidor")
):
    try:
        deleted = await history_service.delete_history_item(identifier, delete_files=delete_files)
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No se encontró la simulación '{identifier}' para eliminar."
            )
        return {
            "status": "success",
            "message": f"Simulación '{identifier}' eliminada del historial."
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error eliminando {identifier}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error eliminando simulación: {str(e)}"
        )


@router.get(
    "/{identifier}/download/kmz",
    summary="Descargar archivo KMZ de una simulación del historial"
)
async def download_history_kmz(identifier: str):
    item = await history_service.get_history_item(identifier)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Simulación no encontrada.")

    nombre_base = item["nombre_base"]
    out_dir = Path(settings.OUTPUT_DIR)
    kmz_path = out_dir / f"{nombre_base}.kmz"

    # Si no existe en disco, regenerarlo al vuelo desde el GeoJSON de Mongo
    if not kmz_path.exists() and item.get("geojson_data"):
        from services.kmz_export import export_geojson_to_kmz
        export_geojson_to_kmz(
            item["geojson_data"],
            kmz_path,
            title=nombre_base,
            nom_dpto=item.get("parametros", {}).get("nom_dpto"),
            nom_muni=item.get("parametros", {}).get("nom_muni")
        )

    if not kmz_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Archivo KMZ no disponible.")

    return FileResponse(
        path=kmz_path,
        media_type="application/vnd.google-earth.kmz",
        filename=f"{nombre_base}.kmz"
    )


@router.get(
    "/{identifier}/download/shapefile",
    summary="Descargar paquete ZIP con Shapefiles de una simulación del historial"
)
async def download_history_shapefile(identifier: str):
    item = await history_service.get_history_item(identifier)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Simulación no encontrada.")

    nombre_base = item["nombre_base"]
    out_dir = Path(settings.OUTPUT_DIR)
    shp_zip = out_dir / f"{nombre_base}_shp.zip"

    # Si no existe o no tiene los shapefiles internos con el nombre correcto, regenerarlo
    if not shp_zip.exists() and item.get("geojson_data"):
        from services.shapefile_export import export_geojson_to_shapefile_zip
        export_geojson_to_shapefile_zip(
            geojson_data=item["geojson_data"],
            output_zip_path=shp_zip,
            custom_prefix=nombre_base,
            nom_dpto=item.get("parametros", {}).get("nom_dpto"),
            nom_muni=item.get("parametros", {}).get("nom_muni")
        )

    if not shp_zip.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Archivo Shapefile ZIP no disponible.")

    return FileResponse(
        path=shp_zip,
        media_type="application/zip",
        filename=f"{nombre_base}_shp.zip"
    )


@router.get(
    "/{identifier}/download/geojson",
    summary="Descargar archivo GeoJSON de una simulación del historial"
)
async def download_history_geojson(identifier: str):
    item = await history_service.get_history_item(identifier)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Simulación no encontrada.")

    nombre_base = item["nombre_base"]
    out_dir = Path(settings.OUTPUT_DIR)
    geojson_path = out_dir / f"{nombre_base}.geojson"

    if not geojson_path.exists() and item.get("geojson_data"):
        import json
        with open(geojson_path, "w", encoding="utf-8") as f:
            json.dump(item["geojson_data"], f)

    if not geojson_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Archivo GeoJSON no disponible.")

    return FileResponse(
        path=geojson_path,
        media_type="application/geo+json",
        filename=f"{nombre_base}.geojson"
    )


@router.get(
    "/{identifier}/download/zip",
    summary="Descargar paquete ZIP completo de una simulación del historial con nombre personalizado"
)
async def download_history_zip(identifier: str):
    item = await history_service.get_history_item(identifier)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Simulación no encontrada.")

    nombre_base = item["nombre_base"]
    out_dir = Path(settings.OUTPUT_DIR)
    zip_path = out_dir / f"{nombre_base}.zip"

    # Si no existe, intentar copiar desde id_corrida.zip o empaquetar archivos de la simulación
    if not zip_path.exists():
        import shutil
        id_corrida = item.get("id_corrida", "")
        cand_zip = out_dir / f"{id_corrida}.zip"
        if cand_zip.exists():
            try:
                shutil.copyfile(cand_zip, zip_path)
            except Exception as e:
                logger.warning(f"Error copiando {cand_zip} a {zip_path}: {e}")
        else:
            # Empaquetar los archivos de la simulación en nombre_base.zip
            try:
                import zipfile
                kmz_path = out_dir / f"{nombre_base}.kmz"
                geojson_path = out_dir / f"{nombre_base}.geojson"
                shp_zip_path = out_dir / f"{nombre_base}_shp.zip"
                with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
                    if kmz_path.exists():
                        z.write(kmz_path, arcname=kmz_path.name)
                    if geojson_path.exists():
                        z.write(geojson_path, arcname=geojson_path.name)
                    if shp_zip_path.exists():
                        z.write(shp_zip_path, arcname=shp_zip_path.name)
            except Exception as e_pkg:
                logger.warning(f"Error generando paquete ZIP {nombre_base}.zip: {e_pkg}")

    if not zip_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Archivo ZIP no disponible.")

    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=f"{nombre_base}.zip"
    )
