import os
import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, List, Optional
from bson import ObjectId

from core.config import settings
from core.naming import generate_custom_run_name, split_run_name, sanitize_filename_part
from data.mongo_client import db
from services.kmz_export import export_geojson_to_kmz
from services.shapefile_export import export_geojson_to_shapefile_zip

logger = logging.getLogger(__name__)
COLLECTION_NAME = "simulation_history"


def _format_doc(doc: Dict[str, Any], include_geojson: bool = True) -> Dict[str, Any]:
    """Convierte _id de BSON ObjectId a str y formatea datetimes a ISO."""
    if not doc:
        return doc
    doc_copy = dict(doc)
    if "_id" in doc_copy:
        doc_copy["id"] = str(doc_copy.pop("_id"))
    if not include_geojson and "geojson_data" in doc_copy:
        del doc_copy["geojson_data"]
    if isinstance(doc_copy.get("creado_en"), datetime):
        doc_copy["creado_en"] = doc_copy["creado_en"].isoformat()
    if isinstance(doc_copy.get("actualizado_en"), datetime):
        doc_copy["actualizado_en"] = doc_copy["actualizado_en"].isoformat()
    return doc_copy


class HistoryService:
    @property
    def collection(self):
        return db[COLLECTION_NAME]

    async def save_simulation(
        self,
        id_corrida: str,
        nombre_cliente: Optional[str],
        tipo: str,
        motor: str,
        parametros: Dict[str, Any],
        geojson_data: Dict[str, Any],
        resumen: Optional[Dict[str, Any]] = None,
        estado: str = "COMPLETED"
    ) -> Dict[str, Any]:
        """
        Almacena una simulación completa en MongoDB y garantiza la generación
        de los archivos de descarga (.kmz, .zip con shapefiles nombrados, .geojson).
        """
        now = datetime.now(timezone.utc)
        nombre_base = generate_custom_run_name(nombre_cliente, date_ref=now)

        # 1. Asegurar generación de archivos en disco con el nombre estándar ddmmaa_nombre
        out_dir = Path(settings.OUTPUT_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)

        geojson_path = out_dir / f"{nombre_base}.geojson"
        kmz_path = out_dir / f"{nombre_base}.kmz"
        shp_zip_path = out_dir / f"{nombre_base}_shp.zip"

        try:
            with open(geojson_path, "w", encoding="utf-8") as f:
                json.dump(geojson_data, f)
        except Exception as e:
            logger.warning(f"Error guardando geojson en disco ({geojson_path}): {e}")

        try:
            export_geojson_to_kmz(
                geojson_data=geojson_data,
                output_kmz_path=kmz_path,
                title=nombre_base,
                nom_dpto=parametros.get("nom_dpto"),
                nom_muni=parametros.get("nom_muni")
            )
        except Exception as e:
            logger.warning(f"Error generando KMZ para {nombre_base}: {e}")

        try:
            export_geojson_to_shapefile_zip(
                geojson_data=geojson_data,
                output_zip_path=shp_zip_path,
                custom_prefix=nombre_base,
                nom_dpto=parametros.get("nom_dpto"),
                nom_muni=parametros.get("nom_muni")
            )
        except Exception as e:
            logger.warning(f"Error generando Shapefiles para {nombre_base}: {e}")

        # Empaquetar paquete completo ZIP con el nombre personalizado (ddmmaa_nombreCliente.zip)
        zip_path = out_dir / f"{nombre_base}.zip"
        raw_zip = out_dir / f"{id_corrida}.zip"
        if raw_zip.exists():
            try:
                shutil.copyfile(raw_zip, zip_path)
            except Exception as e_zip:
                logger.warning(f"Error copiando ZIP oficial a {nombre_base}.zip: {e_zip}")
        else:
            try:
                import zipfile
                with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
                    if kmz_path.exists():
                        z.write(kmz_path, arcname=kmz_path.name)
                    if geojson_path.exists():
                        z.write(geojson_path, arcname=geojson_path.name)
                    if shp_zip_path.exists():
                        z.write(shp_zip_path, arcname=shp_zip_path.name)
                    tdump_file = out_dir / f"{id_corrida}.tdump"
                    if tdump_file.exists():
                        z.write(tdump_file, arcname=f"{nombre_base}.tdump")
            except Exception as e_pkg:
                logger.warning(f"Error generando paquete ZIP completo para {nombre_base}: {e_pkg}")

        # 2. Calcular resumen si no fue suministrado
        if not resumen and geojson_data:
            features = geojson_data.get("features", [])
            pts = [f for f in features if f.get("geometry", {}).get("type") == "Point"]
            lns = [f for f in features if f.get("geometry", {}).get("type") in ("LineString", "MultiLineString")]
            resumen = {
                "total_features": len(features),
                "total_puntos": len(pts),
                "total_lineas": len(lns),
                "departamento": parametros.get("nom_dpto") or geojson_data.get("properties", {}).get("nom_dpto") or "Boyacá",
                "municipio": parametros.get("nom_muni") or geojson_data.get("properties", {}).get("nom_muni") or "Villa de Leyva"
            }

        doc = {
            "id_corrida": id_corrida,
            "nombre_base": nombre_base,
            "nombre_cliente": nombre_cliente or "",
            "tipo": tipo,  # "trayectoria" o "dispersion"
            "motor": motor,  # "local_gdas" o "noaa_ready"
            "estado": estado,
            "creado_en": now,
            "actualizado_en": now,
            "parametros": parametros,
            "resumen": resumen or {},
            "archivos": {
                "geojson_file": f"{nombre_base}.geojson",
                "kmz_file": f"{nombre_base}.kmz",
                "shp_file": f"{nombre_base}_shp.zip",
                "zip_file": f"{nombre_base}.zip",
                "kmz_url": f"/api/v1/history/{nombre_base}/download/kmz",
                "shp_url": f"/api/v1/history/{nombre_base}/download/shapefile",
                "geojson_url": f"/api/v1/history/{nombre_base}/download/geojson",
                "zip_url": f"/api/v1/history/{nombre_base}/download/zip"
            },
            "geojson_data": geojson_data
        }

        # Insertar o actualizar si ya existía id_corrida
        try:
            res = await self.collection.replace_one(
                {"id_corrida": id_corrida},
                doc,
                upsert=True
            )
            if res.upserted_id:
                doc["_id"] = res.upserted_id
            else:
                existing = await self.collection.find_one({"id_corrida": id_corrida})
                if existing:
                    doc["_id"] = existing["_id"]
        except Exception as e:
            logger.error(f"Error persistiendo historial en MongoDB: {e}")

        return _format_doc(doc, include_geojson=True)

    async def list_history(
        self,
        skip: int = 0,
        limit: int = 50,
        tipo: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Lista las consultas ordenadas de más reciente a más antigua.
        Excluye geojson_data por rendimiento.
        """
        filter_query = {}
        if tipo:
            filter_query["tipo"] = tipo

        cursor = self.collection.find(
            filter_query,
            {"geojson_data": 0}  # Excluir payload pesado
        ).sort("creado_en", -1).skip(skip).limit(limit)

        items = []
        async for doc in cursor:
            items.append(_format_doc(doc, include_geojson=False))
        return items

    async def get_history_item(self, identifier: str) -> Optional[Dict[str, Any]]:
        """
        Busca por _id (ObjectId o hex str), nombre_base, o id_corrida.
        Retorna el documento completo con geojson_data.
        """
        query = {"nombre_base": identifier}
        if ObjectId.is_valid(identifier):
            query = {"$or": [{"_id": ObjectId(identifier)}, {"nombre_base": identifier}, {"id_corrida": identifier}]}
        else:
            query = {"$or": [{"nombre_base": identifier}, {"id_corrida": identifier}]}

        doc = await self.collection.find_one(query)
        if not doc:
            return None
        return _format_doc(doc, include_geojson=True)

    async def rename_history_item(
        self,
        identifier: str,
        new_client_name: str
    ) -> Optional[Dict[str, Any]]:
        """
        Renombra una consulta guardada con la regla: ddmmaa_nuevoNombre
        Renombra físicamente los archivos en disco y actualiza MongoDB.
        """
        item = await self.get_history_item(identifier)
        if not item:
            return None

        old_base = item["nombre_base"]
        prefix, _ = split_run_name(old_base)
        clean_new = sanitize_filename_part(new_client_name)
        new_base = f"{prefix}_{clean_new}"

        if old_base == new_base:
            return item

        out_dir = Path(settings.OUTPUT_DIR)

        # 1. Renombrar archivos en disco
        for suffix in [".geojson", ".kmz", "_shp.zip", ".zip"]:
            old_f = out_dir / f"{old_base}{suffix}"
            new_f = out_dir / f"{new_base}{suffix}"
            if old_f.exists():
                try:
                    shutil.move(str(old_f), str(new_f))
                except Exception as e:
                    logger.warning(f"No se pudo renombrar {old_f} a {new_f}: {e}")

        # 2. Si existe el nuevo _shp.zip, regenerarlo para que los shapefiles internos
        # lleven el nuevo prefijo: {new_base}_lineas.shp y {new_base}_puntos.shp
        new_shp_zip = out_dir / f"{new_base}_shp.zip"
        if item.get("geojson_data"):
            try:
                export_geojson_to_shapefile_zip(
                    geojson_data=item["geojson_data"],
                    output_zip_path=new_shp_zip,
                    custom_prefix=new_base,
                    nom_dpto=item.get("parametros", {}).get("nom_dpto"),
                    nom_muni=item.get("parametros", {}).get("nom_muni")
                )
            except Exception as e:
                logger.warning(f"Error regenerando shapefiles con nuevo nombre {new_base}: {e}")

        # 3. Actualizar MongoDB
        now = datetime.now(timezone.utc)
        update_fields = {
            "nombre_base": new_base,
            "nombre_cliente": new_client_name,
            "actualizado_en": now,
            "archivos.geojson_file": f"{new_base}.geojson",
            "archivos.kmz_file": f"{new_base}.kmz",
            "archivos.shp_file": f"{new_base}_shp.zip",
            "archivos.zip_file": f"{new_base}.zip",
            "archivos.kmz_url": f"/api/v1/history/{new_base}/download/kmz",
            "archivos.shp_url": f"/api/v1/history/{new_base}/download/shapefile",
            "archivos.geojson_url": f"/api/v1/history/{new_base}/download/geojson",
            "archivos.zip_url": f"/api/v1/history/{new_base}/download/zip"
        }

        query = {"nombre_base": old_base}
        await self.collection.update_one(query, {"$set": update_fields})
        return await self.get_history_item(new_base)

    async def delete_history_item(self, identifier: str, delete_files: bool = True) -> bool:
        """Elimina una consulta de Mongo y opcionalmente sus archivos en disco."""
        item = await self.get_history_item(identifier)
        if not item:
            return False

        nombre_base = item["nombre_base"]
        if delete_files:
            out_dir = Path(settings.OUTPUT_DIR)
            for sfx in [".geojson", ".kmz", "_shp.zip", ".zip", ".tdump"]:
                p = out_dir / f"{nombre_base}{sfx}"
                if p.exists():
                    try:
                        p.unlink()
                    except Exception as e:
                        logger.warning(f"Error eliminando archivo {p}: {e}")

        # Eliminar de Mongo
        query = {"nombre_base": nombre_base}
        res = await self.collection.delete_one(query)
        return res.deleted_count > 0


history_service = HistoryService()
