import { React, type AllWidgetProps, getAppStore } from 'jimu-core'
import { JimuMapViewComponent, type JimuMapView } from 'jimu-arcgis'
import type { IMConfig } from '../config'

import Graphic from '@arcgis/core/Graphic'
import GraphicsLayer from '@arcgis/core/layers/GraphicsLayer'
import FeatureLayer from '@arcgis/core/layers/FeatureLayer'
import Point from '@arcgis/core/geometry/Point'
import Polyline from '@arcgis/core/geometry/Polyline'
import Polygon from '@arcgis/core/geometry/Polygon'
import * as geometryEngine from '@arcgis/core/geometry/geometryEngine'

const { useState, useEffect, useRef } = React

// Focos de calor y quemas estacionales críticas en Colombia
const FIRE_SOURCES = [
  { name: 'Vichada (Cumaribo)', lat: 4.45, lng: -69.80, region: 'Orinoquía', intensity: 'Muy Alta' },
  { name: 'Meta (La Macarena)', lat: 2.18, lng: -73.78, region: 'Frontera Agroforestal', intensity: 'Crítica' },
  { name: 'Guaviare (San José)', lat: 2.57, lng: -72.64, region: 'Transición Amazónica', intensity: 'Alta' },
  { name: 'Magdalena Medio (Barrancabermeja)', lat: 7.06, lng: -73.85, region: 'Valle Interandino', intensity: 'Moderada' },
  { name: 'Bolívar (Magangué)', lat: 9.24, lng: -74.75, region: 'Caribe y Ciénegas', intensity: 'Moderada' },
  { name: 'Arauca (Llanos Norte)', lat: 6.90, lng: -70.70, region: 'Orinoquía Norte', intensity: 'Alta' },
  { name: 'Caquetá (San Vicente del Caguán)', lat: 2.11, lng: -74.77, region: 'Amazonía Noroccidental', intensity: 'Alta' }
]

// Centroides oficiales de los 32 departamentos de Colombia y Bogotá D.C. para navegación instantánea
const COLOMBIA_DEPT_CENTROIDS: Record<string, { lat: number, lng: number }> = {
  AMAZONAS: { lat: -1.4422, lng: -71.5724 },
  ANTIOQUIA: { lat: 6.5552, lng: -75.8304 },
  ARAUCA: { lat: 6.8427, lng: -70.7607 },
  ATLANTICO: { lat: 10.7011, lng: -74.9602 },
  BOGOTA: { lat: 4.7110, lng: -74.0721 },
  'BOGOTA D.C.': { lat: 4.7110, lng: -74.0721 },
  BOLIVAR: { lat: 8.6231, lng: -74.3312 },
  BOYACA: { lat: 5.7589, lng: -73.1345 },
  CALDAS: { lat: 5.3082, lng: -75.3056 },
  CAQUETA: { lat: 0.8712, lng: -73.8402 },
  CASANARE: { lat: 5.2721, lng: -71.7645 },
  CAUCA: { lat: 2.5023, lng: -76.8521 },
  CESAR: { lat: 9.3401, lng: -73.5211 },
  CHOCO: { lat: 5.5022, lng: -76.8012 },
  CORDOBA: { lat: 8.3512, lng: -75.8021 },
  CUNDINAMARCA: { lat: 4.8012, lng: -74.1023 },
  GUAINIA: { lat: 2.5821, lng: -68.5201 },
  GUAVIARE: { lat: 2.1201, lng: -71.9512 },
  HUILA: { lat: 2.5412, lng: -75.5302 },
  'LA GUAJIRA': { lat: 11.3512, lng: -72.5201 },
  MAGDALENA: { lat: 10.4121, lng: -74.2012 },
  META: { lat: 3.4412, lng: -73.0812 },
  NARINO: { lat: 1.5012, lng: -77.8012 },
  'NORTE DE SANTANDER': { lat: 7.9512, lng: -72.9012 },
  PUTUMAYO: { lat: 0.4412, lng: -76.5012 },
  QUINDIO: { lat: 4.4612, lng: -75.6712 },
  RISARALDA: { lat: 4.9012, lng: -75.9512 },
  'SAN ANDRES': { lat: 12.5512, lng: -81.7012 },
  'SAN ANDRES Y PROVIDENCIA': { lat: 12.5512, lng: -81.7012 },
  'ARCHIPIELAGO DE SAN ANDRES, PROVIDENCIA Y SANTA CATALINA': { lat: 12.5512, lng: -81.7012 },
  SANTANDER: { lat: 6.6412, lng: -73.2612 },
  SUCRE: { lat: 9.0212, lng: -75.1612 },
  TOLIMA: { lat: 4.1012, lng: -75.2012 },
  'VALLE DEL CAUCA': { lat: 3.8012, lng: -76.5012 },
  VAUPES: { lat: 0.1512, lng: -70.7312 },
  VICHADA: { lat: 4.4212, lng: -69.6512 }
}

export default function Widget (props: AllWidgetProps<IMConfig>) {
  const [jimuMapView, setJimuMapView] = useState<JimuMapView>(null)

  const graphicsLayerRef = useRef<GraphicsLayer | null>(null)
  const fireLayerRef = useRef<FeatureLayer | null>(null)
  const smokeLayerRef = useRef<GraphicsLayer | null>(null)
  const hysplitAnimLayerRef = useRef<GraphicsLayer | null>(null)
  const animFrameIdRef = useRef<number | null>(null)
  const isMeasuringRef = useRef<boolean>(false)
  const pointA_Ref = useRef<Point | null>(null)
  const tempMarkerA_Ref = useRef<Graphic | null>(null)
  const altitudeLegendRef = useRef<HTMLDivElement | null>(null)
  const firmsLayerRef = useRef<GraphicsLayer | null>(null)
  const firmsPollRef = useRef<number | null>(null)
  const firmsLegendRef = useRef<HTMLDivElement | null>(null)

  const activeViewChangeHandler = (jmv: JimuMapView) => {
    console.log('[AeroVision Bridge] JimuMapView connected:', !!jmv)
    setJimuMapView(jmv)
  }

  // Cálculo de acimut geodésico (Rumbo de p1 a p2 en grados 0-360, 0=Norte, sentido horario)
  const computeBearing = (lon1: number, lat1: number, lon2: number, lat2: number): number => {
    const rad = Math.PI / 180
    const dLon = (lon2 - lon1) * rad
    const y = Math.sin(dLon) * Math.cos(lat2 * rad)
    const x = Math.cos(lat1 * rad) * Math.sin(lat2 * rad) -
              Math.sin(lat1 * rad) * Math.cos(lat2 * rad) * Math.cos(dLon)
    const deg = Math.atan2(y, x) * 180 / Math.PI
    return (deg + 360) % 360
  }

  // Distancia esférica Haversine en kilómetros
  const getDistanceKm = (lon1: number, lat1: number, lon2: number, lat2: number): number => {
    const dLat = (lat2 - lat1) * Math.PI / 180
    const dLon = (lon2 - lon1) * Math.PI / 180
    const a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
              Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) *
              Math.sin(dLon / 2) * Math.sin(dLon / 2)
    return 6371.0 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a))
  }

  // Cálculo geodésico de traslación esférica (Destino dado origen, distancia en km y rumbo)
  const computeDestination = (lat: number, lng: number, distanceKm: number, bearingDeg: number) => {
    const R = 6371.0
    const rad = Math.PI / 180
    const lat1 = lat * rad
    const lon1 = lng * rad
    const brng = bearingDeg * rad

    const lat2 = Math.asin(
      Math.sin(lat1) * Math.cos(distanceKm / R) +
      Math.cos(lat1) * Math.sin(distanceKm / R) * Math.cos(brng)
    )
    const lon2 = lon1 + Math.atan2(
      Math.sin(brng) * Math.sin(distanceKm / R) * Math.cos(lat1),
      Math.cos(distanceKm / R) - Math.sin(lat1) * Math.sin(lat2)
    )

    return {
      lat: lat2 / rad,
      lng: lon2 / rad
    }
  }

  // Constructor de polígonos cónicos de dispersión atmosférica de humo
  const createPlumeGeometry = (originLat: number, originLng: number, lengthKm: number, spreadDeg: number, downwindDeg: number) => {
    const steps = 8
    const halfSpread = spreadDeg / 2
    const ring: number[][] = []

    // Vértice en el foco de quema
    ring.push([originLng, originLat])

    // Frente curvado de dispersión del penacho
    for (let i = 0; i <= steps; i++) {
      const angle = downwindDeg - halfSpread + (spreadDeg * i / steps)
      const convexFactor = 1.0 - 0.12 * Math.pow((i - steps / 2) / (steps / 2), 2)
      const pt = computeDestination(originLat, originLng, lengthKm * convexFactor, angle)
      ring.push([pt.lng, pt.lat])
    }

    // Regreso al vértice
    ring.push([originLng, originLat])

    return new Polygon({
      rings: [ring],
      spatialReference: { wkid: 4326 }
    })
  }

  // FIRMS: categoría de gravedad e intensidad de la marca según FRP (MW)
  const firmsSeverityForFrp = (frpRaw: any): { color: number[], size: number, label: string } => {
    const frp = Number(frpRaw)
    if (Number.isFinite(frp)) {
      if (frp > 100) return { color: [147, 51, 234, 0.95], size: 15, label: 'Extremo' }
      if (frp >= 20) return { color: [220, 38, 38, 0.95], size: 12.5, label: 'Alto' }
      if (frp >= 5) return { color: [249, 115, 22, 0.93], size: 10.5, label: 'Moderado' }
      return { color: [234, 179, 8, 0.93], size: 9, label: 'Bajo' }
    }
    return { color: [148, 163, 184, 0.9], size: 8, label: 'Sin dato' }
  }

  // FIRMS: renderiza puntos de calor activos en la capa dedicada
  const renderFirmsHotspots = (layer: GraphicsLayer, points: any[]) => {
    layer.removeAll()
    const graphics = points.map((p: any) => {
      const lat = Number(p.latitude)
      const lng = Number(p.longitude)
      if (!Number.isFinite(lat) || !Number.isFinite(lng)) return null

      const confidence = String(p.confidence || 'nominal')
      const severity = firmsSeverityForFrp(p.frp)
      const acqDate = p.acq_date || 'N/A'
      const rawTime = String(p.acq_time || '')
      const acqTime = rawTime.length >= 4
        ? `${rawTime.slice(0, 2)}:${rawTime.slice(2, 4)} UTC`
        : (rawTime || 'N/A')
      const satellite = p.satellite || 'N/A'
      const instrument = p.instrument || 'N/A'
      const frp = p.frp != null ? `${Number(p.frp).toFixed(1)} MW` : 'N/A'
      const brightTi4 = p.bright_ti4 != null ? `${Number(p.bright_ti4).toFixed(1)} K` : 'N/A'
      const deltaT = (p.bright_ti4 != null && p.bright_ti5 != null)
        ? `${(Number(p.bright_ti4) - Number(p.bright_ti5)).toFixed(1)} K`
        : 'N/A'
      const daynight = String(p.daynight || '').toUpperCase() === 'D' ? 'Día' : 'Noche'

      return new Graphic({
        geometry: new Point({ latitude: lat, longitude: lng, spatialReference: { wkid: 4326 } }),
        symbol: {
          type: 'simple-marker',
          color: severity.color,
          size: severity.size,
          outline: { color: [255, 255, 255, 0.9], width: 1.2 }
        },
        attributes: {
          title: `Foco FIRMS · Gravedad ${severity.label} (${satellite})`,
          lat: lat.toFixed(4),
          lon: lng.toFixed(4),
          fecha: acqDate,
          hora: acqTime,
          satelite: `${satellite} (${instrument})`,
          gravedad: severity.label,
          confianza: confidence,
          frp: frp,
          temperatura: brightTi4,
          deltaT: deltaT,
          periodo: daynight
        },
        popupTemplate: {
          title: '{title}',
          content: '<b>Gravedad (por FRP):</b> {gravedad}<br/>' +
                   '<b>Coordenadas:</b> {lat}°, {lon}°<br/>' +
                   '<b>Fecha:</b> {fecha} · <b>Hora:</b> {hora}<br/>' +
                   '<b>Satélite:</b> {satelite}<br/>' +
                   '<b>FRP:</b> {frp}<br/>' +
                   '<b>Temp. Brillo TI4:</b> {temperatura}<br/>' +
                   '<b>ΔT (TI4−TI5):</b> {deltaT}<br/>' +
                   '<b>Confianza:</b> {confianza}<br/>' +
                   '<b>Período:</b> {periodo}'
        }
      })
    }).filter(Boolean) as Graphic[]

    layer.addMany(graphics)
  }

  // FIRMS: elimina la leyenda compacta del mapa
  const hideFirmsLegend = () => {
    const legend = firmsLegendRef.current
    if (legend && jimuMapView?.view?.ui) {
      try { jimuMapView.view.ui.remove(legend) } catch (_) {}
    }
    firmsLegendRef.current = null
  }

  // FIRMS: crea o actualiza la leyenda compacta de convenciones (FRP) en el mapa
  const showOrUpdateFirmsLegend = (count: number, source: string) => {
    const view = jimuMapView?.view
    if (!view?.ui) return

    if (firmsLegendRef.current) {
      try { view.ui.remove(firmsLegendRef.current) } catch (_) {}
      firmsLegendRef.current = null
    }

    const now = new Date()
    const hhmm = `${String(now.getUTCHours()).padStart(2, '0')}:${String(now.getUTCMinutes()).padStart(2, '0')} UTC`
    const bands = [
      { color: '#EAB308', label: '< 5 MW', name: 'Bajo' },
      { color: '#F97316', label: '5–20 MW', name: 'Moderado' },
      { color: '#DC2626', label: '20–100 MW', name: 'Alto' },
      { color: '#9333EA', label: '> 100 MW', name: 'Extremo' }
    ]
    const sourceLabel = source.replace('_NRT', ' · NRT').replace(/_/g, ' ')

    const rowsHtml = bands.map(b => `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;">
        <span style="display:flex;align-items:center;gap:6px;">
          <span style="width:11px;height:11px;border-radius:2px;background:${b.color};border:1px solid rgba(0,0,0,0.25);"></span>
          <span style="font-weight:600;color:#334155;font-variant-numeric:tabular-nums;">${b.label}</span>
        </span>
        <span style="font-size:9.5px;color:#64748b;">${b.name}</span>
      </div>`).join('')

    const div = document.createElement('div')
    div.id = 'aerovision-firms-legend'
    div.style.cssText = 'background:rgba(255,255,255,0.96);backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px);padding:8px 11px;border-radius:6px;box-shadow:0 1px 4px rgba(0,0,0,0.16),0 0 0 1px rgba(0,0,0,0.08);color:#1e293b;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;font-size:10.5px;line-height:1.35;min-width:180px;'
    div.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;border-bottom:1px solid #e2e8f0;padding-bottom:4px;">
        <span style="font-size:10px;font-weight:700;color:#0f172a;text-transform:uppercase;letter-spacing:0.3px;">Focos de Calor · FRP</span>
      </div>
      <div style="display:flex;flex-direction:column;gap:3px;">${rowsHtml}</div>
      <div style="margin-top:6px;padding-top:4px;border-top:1px solid #f1f5f9;display:flex;justify-content:space-between;gap:8px;font-size:9px;color:#94a3b8;">
        <span>NASA FIRMS · ${sourceLabel}</span>
        <span>${count} focos · ${hhmm}</span>
      </div>`

    view.ui.add(div, 'bottom-left')
    firmsLegendRef.current = div
  }

  // FIRMS: obtiene focos activos desde el proxy del backend
  const fetchFirmsHotspots = async (apiUrl: string, source: string, hours: number, date?: string) => {
    const params = new URLSearchParams({ source, hours: String(hours) })
    if (date) params.set('date', date)
    const url = `${apiUrl}?${params.toString()}`
    const resp = await fetch(url)
    if (!resp.ok) {
      throw new Error(`FIRMS HTTP ${resp.status}`)
    }
    const json = await resp.json()
    const points = Array.isArray(json?.points) ? json.points : (Array.isArray(json) ? json : [])
    return { points, count: json?.count ?? points.length, source: json?.source ?? source, note: json?.note }
  }

  useEffect(() => {
    if (!jimuMapView || !jimuMapView.view) return

    console.log('[AeroVision Bridge] Initializing layer & listeners. SpatialReference:', jimuMapView.view.spatialReference?.wkid)

    // 1. Capa de gráficos general para AeroVision (mediciones, marcadores A-B)
    let gLayer = jimuMapView.view.map.findLayerById('aerovision-graphics') as GraphicsLayer
    if (!gLayer) {
      gLayer = new GraphicsLayer({
        id: 'aerovision-graphics',
        title: 'AeroVision Interacciones'
      })
      jimuMapView.view.map.add(gLayer)
    }
    graphicsLayerRef.current = gLayer

    // Helper para obtener lat/lng en WGS84
    const getLatLng = (pt: Point): { lat: number, lng: number } => {
      if (pt.latitude != null && pt.longitude != null) {
        return { lat: pt.latitude, lng: pt.longitude }
      }
      return { lat: pt.y, lng: pt.x }
    }

    // 2. Manejo de clics en el mapa
    const clickHandle = jimuMapView.view.on('click', (event) => {
      console.log('[AeroVision Bridge] Click event detected! isMeasuring:', isMeasuringRef.current, event.mapPoint)
      const mapPt = event.mapPoint
      const coords = getLatLng(mapPt)

      if (isMeasuringRef.current) {
        event.stopPropagation()

        if (!pointA_Ref.current) {
          // PRIMER CLIC: Punto A
          console.log('[AeroVision Bridge] Punto A seleccionado:', coords)
          pointA_Ref.current = mapPt

          const markerA = new Graphic({
            geometry: mapPt,
            symbol: {
              type: 'simple-marker',
              color: [0, 210, 135, 0.95],
              size: 14,
              outline: {
                color: [255, 255, 255],
                width: 2
              }
            },
            attributes: {
              title: 'Punto A (Medición)',
              description: `Lat: ${coords.lat.toFixed(4)}, Lng: ${coords.lng.toFixed(4)}`
            }
          })
          graphicsLayerRef.current?.add(markerA)
          tempMarkerA_Ref.current = markerA

          // Notificar a Flutter
          window.parent.postMessage({
            source: 'ARCGIS_EXB',
            action: 'POINT_A_SELECTED',
            lat: coords.lat,
            lng: coords.lng
          }, '*')
        } else {
          // SEGUNDO CLIC: Punto B
          console.log('[AeroVision Bridge] Punto B seleccionado:', coords)
          const ptA = pointA_Ref.current
          const ptB = mapPt
          const coordsA = getLatLng(ptA)
          const coordsB = coords

          const markerB = new Graphic({
            geometry: ptB,
            symbol: {
              type: 'simple-marker',
              color: [235, 75, 75, 0.95],
              size: 14,
              outline: {
                color: [255, 255, 255],
                width: 2
              }
            },
            attributes: {
              title: 'Punto B (Medición)',
              description: `Lat: ${coordsB.lat.toFixed(4)}, Lng: ${coordsB.lng.toFixed(4)}`
            }
          })
          graphicsLayerRef.current?.add(markerB)

          // Polyline con la referencia espacial de la vista
          const polyline = new Polyline({
            paths: [
              [[ptA.x, ptA.y], [ptB.x, ptB.y]]
            ],
            spatialReference: jimuMapView.view.spatialReference
          })

          let distKm = 0
          try {
            distKm = geometryEngine.geodesicLength(polyline, 'kilometers')
          } catch (err) {
            try {
              distKm = geometryEngine.distance(ptA, ptB, 'kilometers')
            } catch (e2) {
              const dLat = (coordsB.lat - coordsA.lat) * Math.PI / 180
              const dLon = (coordsB.lng - coordsA.lng) * Math.PI / 180
              const a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
                        Math.cos(coordsA.lat * Math.PI / 180) * Math.cos(coordsB.lat * Math.PI / 180) *
                        Math.sin(dLon / 2) * Math.sin(dLon / 2)
              distKm = 6371.0 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a))
            }
          }

          const formattedDist = distKm.toFixed(2)

          const lineGraphic = new Graphic({
            geometry: polyline,
            symbol: {
              type: 'simple-line',
              color: [255, 120, 0, 0.95],
              width: 3,
              style: 'short-dash'
            }
          })
          graphicsLayerRef.current?.add(lineGraphic)

          // Finalizar modo medición
          isMeasuringRef.current = false
          pointA_Ref.current = null
          tempMarkerA_Ref.current = null

          if (jimuMapView?.view?.container) {
            jimuMapView.view.container.style.cursor = 'default'
          }
          if (jimuMapView?.view?.popup) {
            jimuMapView.view.popup.autoOpenEnabled = true
          }

          window.parent.postMessage({
            source: 'ARCGIS_EXB',
            action: 'MEASURE_COMPLETED',
            distanceKm: distKm,
            formatted: `${formattedDist} km`,
            p1: coordsA,
            p2: coordsB
          }, '*')
        }
      } else {
        // Clic normal: realizar hitTest para identificar departamento / municipio si hay capa activa
        jimuMapView.view.hitTest(event).then((response: any) => {
          let detectedDept: string | null = null
          let detectedMun: string | null = null

          if (response?.results?.length) {
            for (const r of response.results) {
              const a = r.graphic?.attributes
              if (a) {
                const d = a.NOMBRE_DPT || a.DPTO_CNMBR || a.NOM_DEPART || a.departamento
                const m = a.NOMBRE_MPI || a.MPIO_CNMBR || a.NOM_MUNICI || a.nombre || a.municipio
                if (d && !detectedDept) detectedDept = String(d).trim()
                if (m && !detectedMun) detectedMun = String(m).trim()
              }
            }
          }

          window.parent.postMessage({
            source: 'ARCGIS_EXB',
            action: 'MAP_CLICKED',
            latitude: coords.lat,
            longitude: coords.lng,
            department: detectedDept,
            municipality: detectedMun
          }, '*')
        }).catch(() => {
          window.parent.postMessage({
            source: 'ARCGIS_EXB',
            action: 'MAP_CLICKED',
            latitude: coords.lat,
            longitude: coords.lng
          }, '*')
        })
      }
    })

    // 3. Notificar que el visor está listo
    window.parent.postMessage({
      source: 'ARCGIS_EXB',
      action: 'MAP_READY',
      loaded: true
    }, '*')

    // 4. Escuchar comandos entrantes desde Flutter
    const handleMessage = (event: MessageEvent) => {
      const data = event.data
      if (!data || typeof data !== 'object') return

      console.log('[AeroVision Bridge] Received message from parent:', data.action, data)

      switch (data.action) {
        // Iniciar modo de medición interactiva con el mouse
        case 'START_MEASURE_MODE': {
          console.log('[AeroVision Bridge] Modo medición activado')
          isMeasuringRef.current = true
          pointA_Ref.current = null
          if (tempMarkerA_Ref.current) {
            graphicsLayerRef.current?.remove(tempMarkerA_Ref.current)
            tempMarkerA_Ref.current = null
          }
          if (jimuMapView?.view?.container) {
            jimuMapView.view.container.style.cursor = 'crosshair'
          }
          if (jimuMapView?.view?.popup) {
            jimuMapView.view.popup.autoOpenEnabled = false
            jimuMapView.view.popup.close()
          }
          window.parent.postMessage({
            source: 'ARCGIS_EXB',
            action: 'MEASURE_MODE_STARTED'
          }, '*')
          break
        }

        // Cancelar modo de medición
        case 'CANCEL_MEASURE_MODE': {
          console.log('[AeroVision Bridge] Modo medición cancelado')
          isMeasuringRef.current = false
          pointA_Ref.current = null
          if (tempMarkerA_Ref.current) {
            graphicsLayerRef.current?.remove(tempMarkerA_Ref.current)
            tempMarkerA_Ref.current = null
          }
          if (jimuMapView?.view?.container) {
            jimuMapView.view.container.style.cursor = 'default'
          }
          if (jimuMapView?.view?.popup) {
            jimuMapView.view.popup.autoOpenEnabled = true
          }
          window.parent.postMessage({
            source: 'ARCGIS_EXB',
            action: 'MEASURE_MODE_CANCELLED'
          }, '*')
          break
        }

        // Agregar marcador puntual
        case 'ADD_MARKER': {
          if (data.lat === undefined || data.lng === undefined) return

          const point = new Point({
            latitude: Number(data.lat),
            longitude: Number(data.lng),
            spatialReference: { wkid: 4326 }
          })

          const markerColor = data.color || [0, 120, 255, 0.9]
          const markerGraphic = new Graphic({
            geometry: point,
            symbol: {
              type: 'simple-marker',
              color: markerColor,
              size: data.size || 12,
              outline: {
                color: [255, 255, 255],
                width: 2
              }
            },
            attributes: {
              title: data.title || 'Ubicación AeroVision',
              description: data.snippet || `Lat: ${data.lat}, Long: ${data.lng}`
            },
            popupTemplate: {
              title: '{title}',
              content: '{description}'
            }
          })

          graphicsLayerRef.current?.add(markerGraphic)

          if (props.config?.autoZoomOnMarker !== false) {
            jimuMapView.view.goTo({
              target: point,
              zoom: data.zoom || 11
            })
          }

          window.parent.postMessage({
            source: 'ARCGIS_EXB',
            action: 'MARKER_ADDED',
            success: true,
            totalMarkers: (graphicsLayerRef.current?.graphics.length || 0)
          }, '*')
          break
        }

        // Medir distancia entre 2 puntos (desde dropdowns de Flutter o directo)
        case 'MEASURE_DISTANCE': {
          if (!data.p1 || !data.p2) return
          console.log('[AeroVision Bridge] MEASURE_DISTANCE ejecutando:', data.p1, data.p2)

          const pt1 = new Point({
            latitude: Number(data.p1.lat),
            longitude: Number(data.p1.lng),
            spatialReference: { wkid: 4326 }
          })
          const pt2 = new Point({
            latitude: Number(data.p2.lat),
            longitude: Number(data.p2.lng),
            spatialReference: { wkid: 4326 }
          })

          // Marcador Punto A (verde)
          const markerA = new Graphic({
            geometry: pt1,
            symbol: {
              type: 'simple-marker',
              color: [0, 210, 135, 0.95],
              size: 14,
              outline: { color: [255, 255, 255], width: 2 }
            },
            attributes: {
              title: data.p1.title || 'Punto A (Origen)'
            },
            popupTemplate: { title: '{title}' }
          })
          graphicsLayerRef.current?.add(markerA)

          // Marcador Punto B (rojo)
          const markerB = new Graphic({
            geometry: pt2,
            symbol: {
              type: 'simple-marker',
              color: [235, 75, 75, 0.95],
              size: 14,
              outline: { color: [255, 255, 255], width: 2 }
            },
            attributes: {
              title: data.p2.title || 'Punto B (Destino)'
            },
            popupTemplate: { title: '{title}' }
          })
          graphicsLayerRef.current?.add(markerB)

          const polyline = new Polyline({
            paths: [
              [[pt1.longitude, pt1.latitude], [pt2.longitude, pt2.latitude]]
            ],
            spatialReference: { wkid: 4326 }
          })

          let distKm = 0
          try {
            distKm = geometryEngine.geodesicLength(polyline, 'kilometers')
          } catch (err) {
            const dLat = (pt2.latitude - pt1.latitude) * Math.PI / 180
            const dLon = (pt2.longitude - pt1.longitude) * Math.PI / 180
            const a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
                      Math.cos(pt1.latitude * Math.PI / 180) * Math.cos(pt2.latitude * Math.PI / 180) *
                      Math.sin(dLon / 2) * Math.sin(dLon / 2)
            distKm = 6371.0 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a))
          }

          const formattedDist = distKm.toFixed(2)

          const lineGraphic = new Graphic({
            geometry: polyline,
            symbol: {
              type: 'simple-line',
              color: [255, 120, 0, 0.95],
              width: 3,
              style: 'short-dash'
            }
          })
          graphicsLayerRef.current?.add(lineGraphic)

          // Enfocar la vista abarcando ambos puntos
          jimuMapView.view.goTo({
            target: [pt1, pt2]
          }, { duration: 1000 })

          window.parent.postMessage({
            source: 'ARCGIS_EXB',
            action: 'DISTANCE_MEASURED',
            distanceKm: distKm,
            formatted: `${formattedDist} km`,
            p1: data.p1,
            p2: data.p2
          }, '*')
          break
        }

        // MÓDULO DE DISPERSIÓN DE QUEMAS Y FOCOS DE CALOR
        case 'TOGGLE_FIRE_DISPERSION': {
          const isEnabled = !!data.enabled
          const windDir = Number(data.windDirection ?? 60.0) // Dirección del viento (grados, 60 = Alisios NE)
          const windSpd = Number(data.windSpeed ?? 18.0) // Velocidad del viento en km/h
          const downwind = (windDir + 180) % 360 // Rumbo hacia donde viaja el humo
          const speedFactor = Math.max(0.6, Math.min(2.5, windSpd / 15.0))

          console.log('[AeroVision Bridge] TOGGLE_FIRE_DISPERSION:', isEnabled, 'Wind:', windDir, 'Downwind:', downwind)

          // 1. Capa de Focos de Calor Activos de la NASA (VIIRS Satellite 375m)
          let fireLayer = jimuMapView.view.map.findLayerById('aerovision-fire-hotspots') as FeatureLayer
          if (isEnabled && !fireLayer) {
            try {
              fireLayer = new FeatureLayer({
                id: 'aerovision-fire-hotspots',
                title: 'Focos de Calor Activos (NASA VIIRS)',
                url: 'https://services9.arcgis.com/RHVPKKQg9nvBgugQ/arcgis/rest/services/Satellite_VIIRS_Thermal_Hotspots_and_Fire_Activity/FeatureServer/0',
                outFields: ['*'],
                opacity: 0.9,
                popupTemplate: {
                  title: 'Foco Térmico Satelital (NASA VIIRS 375m)',
                  content: [
                    {
                      type: 'fields',
                      fieldInfos: [
                        { fieldName: 'CONFIDENCE', label: 'Nivel de Confianza' },
                        { fieldName: 'BRIGHT_TI4', label: 'Temperatura Brillo (K)' },
                        { fieldName: 'ACQ_DATE', label: 'Fecha Detección' },
                        { fieldName: 'ACQ_TIME', label: 'Hora UTC' },
                        { fieldName: 'SATELLITE', label: 'Satélite' }
                      ]
                    }
                  ]
                }
              })
              jimuMapView.view.map.add(fireLayer)
            } catch (err) {
              console.warn('[AeroVision Bridge] Error adding VIIRS FeatureLayer:', err)
            }
          }

          if (fireLayer) {
            fireLayer.visible = isEnabled
            fireLayerRef.current = fireLayer
          }

          // 2. Capa de Simulación de Plumas de Dispersión Atmosférica de Humo
          let smokeLayer = jimuMapView.view.map.findLayerById('aerovision-smoke-plumes') as GraphicsLayer
          if (!smokeLayer) {
            smokeLayer = new GraphicsLayer({
              id: 'aerovision-smoke-plumes',
              title: 'Plumas de Humo y Dispersión de Quemas'
            })
            jimuMapView.view.map.add(smokeLayer)
          }
          smokeLayerRef.current = smokeLayer
          smokeLayer.removeAll()

          if (isEnabled) {
            smokeLayer.visible = true

            // Para cada foco regional de quema en Colombia, generar las 3 zonas cónicas de dispersión
            FIRE_SOURCES.forEach(source => {
              // A. Zona Dispersa (Largo alcance, dilución atmosférica, AOD ~ 0.5-0.8)
              const plumeDispersed = createPlumeGeometry(
                source.lat,
                source.lng,
                240 * speedFactor,
                22,
                downwind
              )
              const gDispersed = new Graphic({
                geometry: plumeDispersed,
                symbol: {
                  type: 'simple-fill',
                  color: [245, 195, 60, 0.22],
                  outline: {
                    color: [220, 180, 50, 0.45],
                    width: 0.8
                  }
                },
                attributes: {
                  title: `Pluma Dispersa - ${source.name}`,
                  zona: 'Dispersión Lejana / Afectación Aérea y AOD',
                  concentracion: 'Media-Baja (Aerosoles difusos)',
                  velocidad: `${windSpd} km/h`,
                  rumbo: `${downwind.toFixed(0)}°`
                },
                popupTemplate: {
                  title: '{title}',
                  content: '<b>Zona:</b> {zona}<br/><b>Concentración:</b> {concentracion}<br/><b>Viento:</b> {velocidad} hacia {rumbo}'
                }
              })
              smokeLayer.add(gDispersed)

              // B. Zona Moderada (Alcance intermedio, PM2.5 elevado 45-80 µg/m³)
              const plumeModerate = createPlumeGeometry(
                source.lat,
                source.lng,
                115 * speedFactor,
                30,
                downwind
              )
              const gModerate = new Graphic({
                geometry: plumeModerate,
                symbol: {
                  type: 'simple-fill',
                  color: [245, 125, 20, 0.38],
                  outline: {
                    color: [240, 110, 10, 0.65],
                    width: 1.2
                  }
                },
                attributes: {
                  title: `Pluma Moderada - ${source.name}`,
                  zona: 'Zona de Afectación Subregional',
                  concentracion: 'Elevada (Humo denso PM2.5)',
                  velocidad: `${windSpd} km/h`,
                  rumbo: `${downwind.toFixed(0)}°`
                },
                popupTemplate: {
                  title: '{title}',
                  content: '<b>Zona:</b> {zona}<br/><b>Concentración:</b> {concentracion}<br/><b>Viento:</b> {velocidad} hacia {rumbo}'
                }
              })
              smokeLayer.add(gModerate)

              // C. Zona Crítica (Cercana al foco, concentración tóxica PM2.5 > 120 µg/m³)
              const plumeCritical = createPlumeGeometry(
                source.lat,
                source.lng,
                42 * speedFactor,
                38,
                downwind
              )
              const gCritical = new Graphic({
                geometry: plumeCritical,
                symbol: {
                  type: 'simple-fill',
                  color: [220, 35, 20, 0.55],
                  outline: {
                    color: [255, 255, 255, 0.85],
                    width: 1.5
                  }
                },
                attributes: {
                  title: `Núcleo Crítico - ${source.name}`,
                  zona: 'Emisión Inmediata de Quema',
                  concentracion: 'Muy Crítica (>150 µg/m³ PM2.5)',
                  velocidad: `${windSpd} km/h`,
                  rumbo: `${downwind.toFixed(0)}°`
                },
                popupTemplate: {
                  title: '{title}',
                  content: '<b>Zona:</b> {zona}<br/><b>Concentración:</b> {concentracion}<br/><b>Viento:</b> {velocidad} hacia {rumbo}'
                }
              })
              smokeLayer.add(gCritical)

              // D. Marcador del Foco de Quema
              const firePt = new Point({
                latitude: source.lat,
                longitude: source.lng,
                spatialReference: { wkid: 4326 }
              })
              const fireMarker = new Graphic({
                geometry: firePt,
                symbol: {
                  type: 'simple-marker',
                  color: [255, 30, 0, 0.95],
                  size: 13,
                  outline: {
                    color: [255, 230, 0, 1],
                    width: 2.2
                  }
                },
                attributes: {
                  title: `Fuente Térmica de Emisión: ${source.name}`,
                  region: source.region,
                  intensidad: source.intensity,
                  impacto: 'Foco de emisión atmosférica de partículas y gases'
                },
                popupTemplate: {
                  title: '{title}',
                  content: '<b>Región:</b> {region}<br/><b>Intensidad:</b> {intensidad}<br/><b>Impacto:</b> {impacto}'
                }
              })
              smokeLayer.add(fireMarker)
            })

            // Centrar vista en Colombia abarcando los llanos y Amazonía si se desea
            jimuMapView.view.goTo({
              target: [-72.5, 4.5],
              zoom: 6
            }, { duration: 1200 })
          } else {
            smokeLayer.visible = false
          }

          // Notificar a Flutter del estado del módulo
          window.parent.postMessage({
            source: 'ARCGIS_EXB',
            action: 'FIRE_DISPERSION_STATUS',
            enabled: isEnabled,
            windDirection: windDir,
            windSpeed: windSpd,
            downwindBearing: downwind,
            sourcesCount: FIRE_SOURCES.length,
            provider: 'NASA VIIRS 375m + Modelo IDEAM'
          }, '*')
          break
        }

        // CAPA DE FOCOS DE CALOR EN TIEMPO REAL (NASA FIRMS)
        case 'TOGGLE_FIRMS_HOTSPOTS': {
          const isEnabled = !!data.enabled
          const source = String(data.source || 'VIIRS_NOAA21_NRT')
          const hours = Number(data.hours || 24)
          const apiUrl = String(data.apiUrl || '')
          const date = data.date ? String(data.date) : undefined

          if (firmsPollRef.current) {
            window.clearInterval(firmsPollRef.current)
            firmsPollRef.current = null
          }

          let firmsLayer = jimuMapView.view.map.findLayerById('aerovision-firms-hotspots') as GraphicsLayer
          if (!firmsLayer) {
            firmsLayer = new GraphicsLayer({
              id: 'aerovision-firms-hotspots',
              title: 'Focos de Calor en Tiempo Real (NASA FIRMS)'
            })
            jimuMapView.view.map.add(firmsLayer)
          }
          firmsLayerRef.current = firmsLayer

          if (!isEnabled) {
            firmsLayer.visible = false
            hideFirmsLegend()
            window.parent.postMessage({
              source: 'ARCGIS_EXB',
              action: 'FIRMS_HOTSPOTS_STATUS',
              enabled: false,
              count: 0,
              firmsSource: source
            }, '*')
            break
          }

          if (!apiUrl) {
            firmsLayer.visible = false
            hideFirmsLegend()
            window.parent.postMessage({
              source: 'ARCGIS_EXB',
              action: 'FIRMS_HOTSPOTS_STATUS',
              enabled: false,
              count: 0,
              firmsSource: source,
              error: 'URL del proxy FIRMS no configurada'
            }, '*')
            break
          }

          const refresh = async () => {
            try {
              const { points, count, note } = await fetchFirmsHotspots(apiUrl, source, hours, date)
              firmsLayer.removeAll()
              renderFirmsHotspots(firmsLayer, points)
              firmsLayer.visible = true
              showOrUpdateFirmsLegend(count ?? points.length, source)
              window.parent.postMessage({
                source: 'ARCGIS_EXB',
                action: 'FIRMS_HOTSPOTS_STATUS',
                enabled: true,
                count: count ?? points.length,
                firmsSource: source,
                note: note || undefined
              }, '*')
            } catch (err) {
              console.warn('[AeroVision Bridge] Error fetching FIRMS hotspots:', err)
              hideFirmsLegend()
              window.parent.postMessage({
                source: 'ARCGIS_EXB',
                action: 'FIRMS_HOTSPOTS_STATUS',
                enabled: false,
                count: 0,
                firmsSource: source,
                error: String((err as Error)?.message || err)
              }, '*')
            }
          }

          refresh()
          // Refresco automático cada 5 minutos mientras la capa esté activa
          firmsPollRef.current = window.setInterval(refresh, 5 * 60 * 1000)
          break
        }

        // RENDERIZAR TRAYECTORIA ATMOSFÉRICA REAL HYSPLIT (GEOJSON) CON DIRECCIÓN Y ANIMACIÓN
        case 'LOAD_SIMULATION':
        case 'LOAD_HYSPLIT_TRAJECTORY': {
          const geojson = data.geojson
          if (!geojson || !geojson.features) break

          // 1. Cancelar animación previa si existía
          if (animFrameIdRef.current) {
            cancelAnimationFrame(animFrameIdRef.current)
            animFrameIdRef.current = null
          }

          let hysplitLayer = jimuMapView.view.map.findLayerById('aerovision-hysplit-trajectories') as GraphicsLayer
          if (!hysplitLayer) {
            hysplitLayer = new GraphicsLayer({
              id: 'aerovision-hysplit-trajectories',
              title: 'Trayectorias Atmosféricas HYSPLIT (NOAA/IDEAM)'
            })
            jimuMapView.view.map.add(hysplitLayer)
          }
          hysplitLayer.removeAll()
          hysplitLayer.visible = true

          let munLayer = jimuMapView.view.map.findLayerById('aerovision-hysplit-municipalities') as GraphicsLayer
          if (!munLayer) {
            munLayer = new GraphicsLayer({
              id: 'aerovision-hysplit-municipalities',
              title: 'Municipios en Trayectoria Atmosférica'
            })
            // Insertar capa de municipios debajo de las líneas de trayectoria
            jimuMapView.view.map.add(munLayer, 0)
          }
          munLayer.removeAll()
          munLayer.visible = true

          let animLayer = jimuMapView.view.map.findLayerById('aerovision-hysplit-animation') as GraphicsLayer
          if (!animLayer) {
            animLayer = new GraphicsLayer({
              id: 'aerovision-hysplit-animation',
              title: 'Animación de Flujo Atmosférico'
            })
            jimuMapView.view.map.add(animLayer)
          }
          animLayer.removeAll()
          animLayer.visible = true
          hysplitAnimLayerRef.current = animLayer
          try {
            // Asegurar que la capa de animación esté en el nivel superior para visibilidad óptima
            jimuMapView.view.map.reorder(animLayer, jimuMapView.view.map.layers.length - 1)
          } catch (_) {}

          const geometriesToZoom: any[] = []
          let trajectoryLineCoords: number[][] | null = null
          const allTrajectoryLines: Array<{
            coords: number[][]
            levelAgl: number
            direction: string
            color: number[]
          }> = []
          let receptorCoord: [number, number] | null = null

          // Función espacial oficial para consultar e iluminar los municipios atravesados
          const fetchIntersectedMunicipalities = async (lineCoords: number[][]) => {
            try {
              // Muestreo equilibrado para no saturar la URL en trayectorias de alta resolución
              const step = Math.max(1, Math.floor(lineCoords.length / 28))
              const sampledCoords: number[][] = []
              for (let i = 0; i < lineCoords.length; i += step) {
                sampledCoords.push(lineCoords[i])
              }
              if (lineCoords.length > 0 && sampledCoords[sampledCoords.length - 1] !== lineCoords[lineCoords.length - 1]) {
                sampledCoords.push(lineCoords[lineCoords.length - 1])
              }

              const params = new URLSearchParams({
                geometry: JSON.stringify({
                  paths: [sampledCoords],
                  spatialReference: { wkid: 4326 }
                }),
                geometryType: 'esriGeometryPolyline',
                spatialRel: 'esriSpatialRelIntersects',
                returnGeometry: 'true',
                outFields: 'MpNombre,Depto,MpCodigo',
                outSR: '4326',
                f: 'json'
              })

              const resp = await fetch('https://services7.arcgis.com/e2M5JRjf6HcmygSb/arcgis/rest/services/Municipios_Distritos_y_Areas_no_municipalizadas_de_Colombia/FeatureServer/0/query', {
                method: 'POST',
                headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                body: params.toString()
              })

              const dataFs = await resp.json()
              if (dataFs?.features?.length > 0) {
                const detectedMuns: string[] = []
                const munPolygonsList: Array<{ name: string, dept: string, polygon: Polygon }> = []

                dataFs.features.forEach((featMun: any) => {
                  const a = featMun.attributes || {}
                  const mName = a.MpNombre || a.NOMBRE_MPI || 'Municipio'
                  const dName = a.Depto || a.DPTO_CNMBR || ''
                  const label = `${mName} (${dName})`.trim()
                  if (!detectedMuns.includes(label)) {
                    detectedMuns.push(label)
                  }

                  if (featMun.geometry?.rings?.length > 0) {
                    const munPolygon = new Polygon({
                      rings: featMun.geometry.rings,
                      spatialReference: { wkid: 4326 }
                    })
                    munPolygonsList.push({ name: mName, dept: dName, polygon: munPolygon })

                    // NOTA: Se conserva el cálculo espacial para enriquecer los puntos y enviar
                    // el listado de municipios sobrevolados al panel y reportes descargables,
                    // pero se omite iluminar visualmente cada polígono en el mapa para evitar sobrecarga visual.
                  }
                })

                // 3. Resolver pertenencia espacial exacta de cada punto de la trayectoria
                if (munPolygonsList.length > 0 && hysplitLayer) {
                  const updatedPointsPayload: Array<{ id: any, nom_muni: string, nom_dpto: string, lat: number, lon: number }> = []

                  hysplitLayer.graphics.forEach((g: Graphic) => {
                    if (g.geometry?.type === 'point' && g.attributes?.id) {
                      const ptGeom = g.geometry as Point
                      for (const mp of munPolygonsList) {
                        const inside = mp.polygon.contains(ptGeom) || (geometryEngine && geometryEngine.intersects(mp.polygon, ptGeom))
                        if (inside) {
                          g.attributes.nom_muni = mp.name
                          g.attributes.nom_dpto = mp.dept
                          g.attributes.title = `Punto ${g.attributes.id}: ${mp.name} (${mp.dept})`
                          updatedPointsPayload.push({
                            id: g.attributes.id,
                            nom_muni: mp.name,
                            nom_dpto: mp.dept,
                            lat: ptGeom.latitude,
                            lon: ptGeom.longitude
                          })
                          break
                        }
                      }
                    }
                  })

                  if (updatedPointsPayload.length > 0) {
                    window.parent.postMessage({
                      source: 'ARCGIS_EXB',
                      action: 'TRAJECTORY_POINTS_ENRICHED',
                      points: updatedPointsPayload
                    }, '*')
                  }
                }

                if (detectedMuns.length > 0) {
                  window.parent.postMessage({
                    source: 'ARCGIS_EXB',
                    action: 'TRAJECTORY_MUNICIPALITIES_DETECTED',
                    municipalities: detectedMuns
                  }, '*')
                }
              }
            } catch (errFs) {
              console.warn('[AeroVision Bridge] Error consultando municipios en FeatureServer:', errFs)
            }
          }

          geojson.features.forEach((feat: any) => {
            const geomType = feat.geometry?.type
            const props = feat.properties || {}

            if (geomType === 'LineString' && feat.geometry.coordinates?.length) {
              const coords = feat.geometry.coordinates as number[][]
              trajectoryLineCoords = coords

              const polyline = new Polyline({
                paths: [coords],
                spatialReference: { wkid: 4326 }
              })
              geometriesToZoom.push(polyline)

              const levelAgl = props.level_agl_m ?? props.altura_agl_m ?? 500
              const direction = props.direction ?? props.direccion ?? 'Atras'
              const duration = props.duration_hours ?? props.duracion_h ?? 48

              // Ejecutar la consulta espacial oficial para iluminar las ciudades/municipios atravesados
              fetchIntersectedMunicipalities(coords)

              // Color institucional según nivel AGL o GeoJSON
              const lineColor = props.color_rgb && props.color_rgb[0] !== 0
                ? props.color_rgb
                : (levelAgl === 100 ? [2, 132, 199, 1] : (levelAgl === 500 ? [14, 165, 233, 1] : [99, 102, 241, 1]))

              allTrajectoryLines.push({
                coords,
                levelAgl,
                direction,
                color: lineColor
              })

              // 1. Resplandor exterior (Glow line) para máxima visibilidad sobre cualquier fondo
              const glowLine = new Graphic({
                geometry: polyline,
                symbol: {
                  type: 'simple-line',
                  color: [lineColor[0], lineColor[1], lineColor[2], 0.35],
                  width: levelAgl === 100 ? 7.2 : (levelAgl === 500 ? 6.4 : 5.6),
                  style: 'solid'
                }
              })
              hysplitLayer.add(glowLine)

              // 2. Línea vectorial central de alta definición
              const trajDpto = props.nom_dpto || geojson.properties?.nom_dpto || 'Boyacá'
              const trajMuni = props.nom_muni || geojson.properties?.nom_muni || 'Villa de Leyva'
              const trajNum = props.num_trayc || 'T1'
              const trajTipo = props.tipo_trayc || (direction === 'Atras' ? 'Backward' : 'Forward')

              const lineGraphic = new Graphic({
                geometry: polyline,
                symbol: {
                  type: 'simple-line',
                  color: [lineColor[0], lineColor[1], lineColor[2], 0.96],
                  width: levelAgl === 100 ? 3.6 : (levelAgl === 500 ? 3.0 : 2.5),
                  style: 'solid'
                },
                attributes: {
                  title: `Trayectoria ${trajNum}: ${trajMuni} (${trajDpto})`,
                  nom_dpto: trajDpto,
                  nom_muni: trajMuni,
                  tipo_trayc: trajTipo,
                  num_trayc: trajNum,
                  fecha: props.fecha || geojson.properties?.fecha_inicio_utc || '',
                  hora: props.hora || '',
                  duracion: props.duracion || `${Math.abs(duration)} horas`,
                  level: `${levelAgl}m AGL`,
                  meteo: props.meteorologia || geojson.properties?.meteorologia || 'GDAS1 NOAA',
                  corrida: props.id_corrida || geojson.properties?.id_corrida || 'HYSPLIT Run',
                  source: geojson.properties?.source || 'NOAA HYSPLIT Engine'
                },
                popupTemplate: {
                  title: '{title}',
                  content: '<b>Departamento:</b> {nom_dpto}<br/>' +
                           '<b>Municipio:</b> {nom_muni}<br/>' +
                           '<b>Tipo:</b> {tipo_trayc} | <b>Trayectoria:</b> {num_trayc}<br/>' +
                           '<b>Duración:</b> {duracion}<br/>' +
                           '<b>Nivel Inicial:</b> {level}<br/>' +
                           '<b>Meteorología:</b> {meteo}<br/>' +
                           '<b>Corrida:</b> {corrida}'
                }
              })
              hysplitLayer.add(lineGraphic)
            } else if (geomType === 'Point' && feat.geometry.coordinates?.length >= 2) {
              const pt = new Point({
                longitude: feat.geometry.coordinates[0],
                latitude: feat.geometry.coordinates[1],
                spatialReference: { wkid: 4326 }
              })
              geometriesToZoom.push(pt)

              const hour = props.hour ?? props.edad_h ?? 0
              const isFireOrigin = props.type === 'fire_origin'
              const isOrigin = !isFireOrigin && (props.type === 'trajectory_origin' || Math.abs(Number(hour)) < 0.001)
              const alt = props.altitude_agl_m ?? props.altura_agl_m ?? 'N/A'
              const pres = props.pressure_hpa ?? props.presion_hpa ?? 'N/A'
              const time = props.time_utc ?? props.fecha_hora ?? 'N/A'

              const ptDpto = props.nom_dpto || geojson.properties?.nom_dpto || 'Boyacá'
              const ptMuni = props.nom_muni || geojson.properties?.nom_muni || 'Villa de Leyva'
              const ptNum = props.num_trayc || 'T1'
              const ptTipo = props.tipo_trayc || (geojson.properties?.direccion === 'Atras' ? 'Backward' : 'Forward')
              const ptDuracion = props.duracion || (geojson.properties?.duracion_h ? `${Math.abs(geojson.properties.duracion_h)} horas` : '48 horas')

              if (isFireOrigin) {
                // Marcador de foco de quema activo (Rojo vivo con borde blanco para destacar sobre el mapa de calor)
                const fireGraphic = new Graphic({
                  geometry: pt,
                  symbol: {
                    type: 'simple-marker',
                    color: [220, 38, 38, 0.95],
                    size: 11,
                    outline: {
                      color: [255, 255, 255],
                      width: 2.0
                    }
                  },
                  attributes: {
                    title: props.title || `Fuente de Emisión: ${props.fire_name || 'Foco Térmico'}`,
                    region: props.fire_region || 'Colombia',
                    intensidad: props.fire_intensity || 'Alta',
                    emision: props.emission_rate || '100 kg/h PM2.5',
                    lat: pt.latitude.toFixed(4),
                    lon: pt.longitude.toFixed(4)
                  },
                  popupTemplate: {
                    title: '{title}',
                    content: '<b>Región:</b> {region}<br/>' +
                             '<b>Intensidad Térmica:</b> {intensidad}<br/>' +
                             '<b>Tasa de Emisión:</b> {emision}<br/>' +
                             '<b>Coordenadas:</b> {lat}°, {lon}°'
                  }
                })
                hysplitLayer.add(fireGraphic)
              } else if (isOrigin) {
                receptorCoord = [feat.geometry.coordinates[0], feat.geometry.coordinates[1]]

                // Marcador del punto de llegada/receptor (t = 0)
                const originGraphic = new Graphic({
                  geometry: pt,
                  symbol: {
                    type: 'simple-marker',
                    color: [15, 23, 42, 0.95], // Dark Navy Slate
                    size: 11,
                    outline: {
                      color: [255, 255, 255],
                      width: 2.2
                    }
                  },
                  attributes: {
                    title: `Punto Receptor (t = 0 h): ${ptMuni} (${ptDpto})`,
                    id: props.id || 1000,
                    id_1: props.id_1 || 1000,
                    id_12: props.id_12 || 1000,
                    nom_dpto: ptDpto,
                    nom_muni: ptMuni,
                    tipo_trayc: ptTipo,
                    num_trayc: ptNum,
                    fecha: props.fecha || time,
                    hora: props.hora || '',
                    duracion: props.duracion || ptDuracion,
                    metros_MSL: alt !== 'N/A' ? `${alt}` : '2050',
                    longitud_x: pt.longitude.toFixed(7),
                    latitud_y: pt.latitude.toFixed(7),
                    alt: `${alt} m AGL`,
                    time: `${time}`,
                    corrida: props.id_corrida || 'HYSPLIT'
                  },
                  popupTemplate: {
                    title: '{title}',
                    content: '<b>Municipio:</b> {nom_muni} ({nom_dpto})<br/>' +
                             '<b>Tipo:</b> {tipo_trayc} | <b>Trayectoria:</b> {num_trayc}<br/>' +
                             '<b>Fecha / Hora:</b> {fecha} {hora}<br/>' +
                             '<b>Punto Receptor (t = 0):</b> {time} UTC<br/>' +
                             '<b>Altitud Inicial:</b> {alt}<br/>' +
                             '<b>Coordenadas:</b> {longitud_x}, {latitud_y}<br/>' +
                             '<b>Corrida:</b> {corrida}'
                  }
                })
                hysplitLayer.add(originGraphic)
              } else {
                // Representación de diagrama térmico de calor para cada punto según su altitud AGL
                const altNum = typeof alt === 'number' ? alt : (parseFloat(String(alt)) || 500.0)
                let thermalColor = [6, 182, 212, 0.95] // <500m (Cyan)
                let altCategory = 'Superficie (< 500 m AGL)'
                if (altNum >= 3200) {
                  thermalColor = [168, 85, 247, 0.95] // Purple
                  altCategory = 'Troposfera Alta (≥ 3200 m AGL)'
                } else if (altNum >= 2200) {
                  thermalColor = [249, 115, 22, 0.95] // Orange
                  altCategory = 'Troposfera Media (2200 - 3200 m AGL)'
                } else if (altNum >= 1200) {
                  thermalColor = [234, 179, 8, 0.95] // Yellow / Amber
                  altCategory = 'Tope Capa Mezcla (1200 - 2200 m AGL)'
                } else if (altNum >= 500) {
                  thermalColor = [34, 197, 94, 0.95] // Green
                  altCategory = 'Capa Límite Planetaria (500 - 1200 m AGL)'
                }

                // Halo térmico exterior translúcido (efecto mapa de calor en trayectoria)
                const haloGraphic = new Graphic({
                  geometry: pt,
                  symbol: {
                    type: 'simple-marker',
                    color: [thermalColor[0], thermalColor[1], thermalColor[2], 0.32],
                    size: 15,
                    outline: null
                  }
                })
                hysplitLayer.add(haloGraphic)

                // Núcleo del nodo con color térmico calibrado y borde blanco nítido
                const nodeGraphic = new Graphic({
                  geometry: pt,
                  symbol: {
                    type: 'simple-marker',
                    color: thermalColor,
                    size: 8.5,
                    outline: {
                      color: [255, 255, 255, 0.95],
                      width: 1.6
                    }
                  },
                  attributes: {
                    title: `Nodo de Advección: t = ${hour > 0 ? '+' : ''}${hour} h (${ptNum})`,
                    id: props.id || (1000 + (props.step || Math.abs(Number(hour)))),
                    id_1: props.id_1 || (1000 + (props.step || Math.abs(Number(hour)))),
                    id_12: props.id_12 || (1000 + (props.step || Math.abs(Number(hour)))),
                    nom_dpto: ptDpto,
                    nom_muni: ptMuni,
                    tipo_trayc: ptTipo,
                    num_trayc: ptNum,
                    fecha: props.fecha || time,
                    hora: props.hora || '',
                    duracion: props.duracion || ptDuracion,
                    metros_MSL: `${altNum.toFixed(1)}`,
                    longitud_x: pt.longitude.toFixed(7),
                    latitud_y: pt.latitude.toFixed(7),
                    alt: `${altNum.toFixed(0)} m AGL`,
                    alt_category: altCategory,
                    pres: pres !== 'N/A' ? `${pres} hPa` : 'N/A',
                    time: `${time}`
                  },
                  popupTemplate: {
                    title: '{title}',
                    content: '<b>Municipio:</b> {nom_muni} ({nom_dpto})<br/>' +
                             '<b>Tipo:</b> {tipo_trayc} | <b>Trayectoria:</b> {num_trayc}<br/>' +
                             '<b>Fecha / Hora:</b> {fecha} {hora}<br/>' +
                             '<b>Altitud:</b> {alt} ({metros_MSL} m MSL)<br/>' +
                             '<b>Capa Atmosférica:</b> {alt_category}<br/>' +
                             '<b>Presión:</b> {pres}<br/>' +
                             '<b>Coordenadas:</b> {longitud_x}, {latitud_y}'
                  }
                })
                hysplitLayer.add(nodeGraphic)
              }
            } else if ((geomType === 'Polygon' || geomType === 'MultiPolygon') && feat.geometry.coordinates?.length) {
              const rings = geomType === 'Polygon'
                ? feat.geometry.coordinates
                : feat.geometry.coordinates[0]

              const poly = new Polygon({
                rings: rings,
                spatialReference: { wkid: 4326 }
              })
              geometriesToZoom.push(poly)

              // Paleta térmica de dispersión y concentración HYSPLIT hycs_std (concplot oficial)
              const rgba = props.color_rgba || [249, 115, 22, 0.50]
              const levelName = props.level_name || `Nivel ${props.level_code || ''}`
              const concRange = props.concentracion_rango || `${props.conc_threshold ?? ''} ${props.unidad || 'mass/m³'}`
              const desc = props.descripcion || 'Dispersión y concentración atmosférica de humo'
              const strokeColor = [
                rgba[0],
                rgba[1],
                rgba[2],
                Math.min(1.0, (rgba[3] || 0.5) + 0.35)
              ]

              const polyGraphic = new Graphic({
                geometry: poly,
                symbol: {
                  type: 'simple-fill',
                  color: rgba,
                  outline: {
                    color: strokeColor,
                    width: 1.5
                  }
                },
                attributes: {
                  title: props.title || `Isolínea de Concentración: ${levelName}`,
                  nivel: levelName,
                  concentracion: concRange,
                  descripcion: desc,
                  modelo: geojson.properties?.model || 'NOAA HYSPLIT hycs_std / concplot',
                  capa: `0 - ${geojson.properties?.release_top_agl || 100} m AGL`
                },
                popupTemplate: {
                  title: '{title}',
                  content: '<b>Nivel de Humo:</b> {nivel}<br/>' +
                           '<b>Concentración:</b> {concentracion}<br/>' +
                           '<b>Capa Vertical:</b> {capa}<br/>' +
                           '<b>Diagnóstico:</b> {descripcion}<br/>' +
                           '<b>Motor Físico:</b> {modelo}'
                }
              })
              hysplitLayer.add(polyGraphic)
            }
          })

          // 2. GENERAR FLECHAS DIRECCIONALES Y EFECTO DE ANIMACIÓN DE FLUJO
          const linesToAnimate = allTrajectoryLines.length > 0
            ? allTrajectoryLines
            : (trajectoryLineCoords && trajectoryLineCoords.length >= 2
                ? [{ coords: trajectoryLineCoords, levelAgl: 500, direction: 'Atras', color: [14, 165, 233, 1] }]
                : [])

          const flowPaths: Array<{
            segments: Array<{
              lon1: number
              lat1: number
              lon2: number
              lat2: number
              lengthKm: number
              bearing: number
              startDistKm: number
            }>
            totalDistKm: number
            color: number[]
          }> = []

          linesToAnimate.forEach(traj => {
            let coords = traj.coords
            if (coords.length < 2) return

            // Orientar el flujo físico de la masa de aire (de pasado hacia presente)
            const isBackward = traj.direction === 'Atras' || traj.direction === 'backward' || traj.direction === 'Backward'
            if (isBackward && receptorCoord) {
              const distFirst = getDistanceKm(coords[0][0], coords[0][1], receptorCoord[0], receptorCoord[1])
              const distLast = getDistanceKm(coords[coords.length - 1][0], coords[coords.length - 1][1], receptorCoord[0], receptorCoord[1])
              if (distFirst < distLast) {
                // Invertir para que viaje desde el origen en el pasado hacia el punto receptor
                coords = [...coords].reverse()
              }
            }

            const segments: Array<{
              lon1: number
              lat1: number
              lon2: number
              lat2: number
              lengthKm: number
              bearing: number
              startDistKm: number
            }> = []

            let totalDistKm = 0
            for (let i = 0; i < coords.length - 1; i++) {
              const p1 = coords[i]
              const p2 = coords[i + 1]
              const dist = getDistanceKm(p1[0], p1[1], p2[0], p2[1])
              if (dist > 0.01) {
                const brg = computeBearing(p1[0], p1[1], p2[0], p2[1])
                segments.push({
                  lon1: p1[0],
                  lat1: p1[1],
                  lon2: p2[0],
                  lat2: p2[1],
                  lengthKm: dist,
                  bearing: brg,
                  startDistKm: totalDistKm
                })
                totalDistKm += dist
              }
            }

            if (segments.length > 0 && totalDistKm > 0) {
              flowPaths.push({
                segments,
                totalDistKm,
                color: traj.color
              })

              // A. Flechas fijas guía de dirección a lo largo del recorrido (cada ~45 km)
              const staticArrowsCount = Math.min(10, Math.max(3, Math.floor(totalDistKm / 45)))
              for (let i = 1; i <= staticArrowsCount; i++) {
                const sampleDist = (i / (staticArrowsCount + 1)) * totalDistKm
                let d = sampleDist % totalDistKm
                if (d < 0) d += totalDistKm

                let pos = { lon: segments[0].lon1, lat: segments[0].lat1, bearing: segments[0].bearing }
                for (let sIdx = 0; sIdx < segments.length; sIdx++) {
                  const s = segments[sIdx]
                  if (d >= s.startDistKm && d <= s.startDistKm + s.lengthKm) {
                    const ratio = s.lengthKm > 0 ? (d - s.startDistKm) / s.lengthKm : 0
                    pos = {
                      lon: s.lon1 + (s.lon2 - s.lon1) * ratio,
                      lat: s.lat1 + (s.lat2 - s.lat1) * ratio,
                      bearing: s.bearing
                    }
                    break
                  }
                }

                const staticArrowGraphic = new Graphic({
                  geometry: new Point({
                    longitude: pos.lon,
                    latitude: pos.lat,
                    spatialReference: { wkid: 4326 }
                  }),
                  symbol: {
                    type: 'simple-marker',
                    path: 'M -4,6 L 0,-6 L 4,6 L 0,2 Z', // Punta de flecha elegante apuntando al rumbo del viento
                    size: 11.5,
                    color: [traj.color[0], traj.color[1], traj.color[2], 0.92],
                    angle: pos.bearing,
                    outline: {
                      color: [255, 255, 255, 0.95],
                      width: 1.4
                    }
                  }
                })
                hysplitLayer.add(staticArrowGraphic)
              }
            }
          })

          // B. ANIMACIÓN CONTINUA DE FLECHAS Y PULSOS EN MOVIMIENTO QUE SIGUEN LA TRAYECTORIA
          if (flowPaths.length > 0) {
            let startAnimationTime: number | null = null
            const animationCycleDurationMs = 5000 // Ciclo suave de 5 segundos
            const arrowsPerLine = 4

            const runFlowAnimation = (currentTime: number) => {
              if (!startAnimationTime) startAnimationTime = currentTime
              const elapsedMs = currentTime - startAnimationTime
              const cycleProgress = (elapsedMs % animationCycleDurationMs) / animationCycleDurationMs

              const currentGraphics: Graphic[] = []

              flowPaths.forEach(fp => {
                const { segments, totalDistKm, color } = fp
                for (let k = 0; k < arrowsPerLine; k++) {
                  const arrowFraction = (cycleProgress + k / arrowsPerLine) % 1.0
                  const currentDistance = arrowFraction * totalDistKm
                  let d = currentDistance % totalDistKm
                  if (d < 0) d += totalDistKm

                  let pos = { lon: segments[0].lon1, lat: segments[0].lat1, bearing: segments[0].bearing }
                  for (let sIdx = 0; sIdx < segments.length; sIdx++) {
                    const s = segments[sIdx]
                    if (d >= s.startDistKm && d <= s.startDistKm + s.lengthKm) {
                      const ratio = s.lengthKm > 0 ? (d - s.startDistKm) / s.lengthKm : 0
                      pos = {
                        lon: s.lon1 + (s.lon2 - s.lon1) * ratio,
                        lat: s.lat1 + (s.lat2 - s.lat1) * ratio,
                        bearing: s.bearing
                      }
                      break
                    }
                  }

                  // 1. Halo difuso del pulso de viento
                  currentGraphics.push(new Graphic({
                    geometry: new Point({
                      longitude: pos.lon,
                      latitude: pos.lat,
                      spatialReference: { wkid: 4326 }
                    }),
                    symbol: {
                      type: 'simple-marker',
                      color: [color[0], color[1], color[2], 0.30],
                      size: 20,
                      outline: null
                    }
                  }))

                  // 2. Flecha dinámica de flujo (aerodinámica, blanca con borde vívido)
                  currentGraphics.push(new Graphic({
                    geometry: new Point({
                      longitude: pos.lon,
                      latitude: pos.lat,
                      spatialReference: { wkid: 4326 }
                    }),
                    symbol: {
                      type: 'simple-marker',
                      path: 'M -5,8 L 0,-8 L 5,8 L 0,3.5 Z', // Flecha apuntando al rumbo del viento
                      size: 14.5,
                      color: [255, 255, 255, 0.98],
                      angle: pos.bearing,
                      outline: {
                        color: [color[0], color[1], color[2], 1.0],
                        width: 2.2
                      }
                    }
                  }))
                }
              })

              // Forzar actualización WebGL en cada cuadro reemplazando las geometrías en la capa
              animLayer.removeAll()
              animLayer.addMany(currentGraphics)

              animFrameIdRef.current = requestAnimationFrame(runFlowAnimation)
            }

            animFrameIdRef.current = requestAnimationFrame(runFlowAnimation)
          }

          // Mostrar o actualizar la Leyenda Oficial (Dispersión de Concentración vs Altitud de Trayectoria)
          const isConcentration = geojson.properties?.simulation_type === 'concentration_dispersion'
          if (altitudeLegendRef.current && jimuMapView?.view?.ui) {
            try {
              jimuMapView.view.ui.remove(altitudeLegendRef.current)
            } catch (_) {}
            altitudeLegendRef.current = null
          }

          if (jimuMapView?.view?.ui) {
            const legendDiv = document.createElement('div')
            legendDiv.id = 'aerovision-hysplit-legend'
            legendDiv.style.background = 'rgba(255, 255, 255, 0.96)'
            legendDiv.style.backdropFilter = 'blur(6px)'
            ;(legendDiv.style as any)['-webkit-backdrop-filter'] = 'blur(6px)'
            legendDiv.style.padding = '10px 14px'
            legendDiv.style.borderRadius = '6px'
            legendDiv.style.boxShadow = '0 1px 4px rgba(0, 0, 0, 0.16), 0 0 0 1px rgba(0, 0, 0, 0.08)'
            legendDiv.style.color = '#1e293b'
            legendDiv.style.fontFamily = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'
            legendDiv.style.fontSize = '11px'
            legendDiv.style.minWidth = '220px'
            legendDiv.style.lineHeight = '1.35'

            if (isConcentration) {
              const maxConc = geojson.properties?.max_concentration || 'N/A'
              const unit = geojson.properties?.release_units === 'mass' ? 'mass/m³' : (geojson.properties?.units || 'mass/m³')
              const legendLevels = (geojson.properties?.legend_levels as any[]) || []

              let levelsHtml = ''
              if (legendLevels && legendLevels.length > 0) {
                levelsHtml = legendLevels.slice().reverse().map(lvl => {
                  const rgba = lvl.color_rgba || [249, 115, 22, 0.65]
                  const bg = `rgba(${rgba[0]}, ${rgba[1]}, ${rgba[2]}, ${rgba[3] || 0.7})`
                  const border = `rgb(${rgba[0]}, ${rgba[1]}, ${rgba[2]})`
                  return `
                    <div style="display: flex; align-items: center; justify-content: space-between;">
                      <div style="display: flex; align-items: center; gap: 6px;">
                        <span style="width: 14px; height: 10px; border-radius: 2px; background: ${bg}; border: 1px solid ${border};"></span>
                        <span style="font-weight: 600; color: #334155;">${lvl.label}</span>
                      </div>
                    </div>
                  `
                }).join('')
              } else {
                levelsHtml = `
                  <div style="display: flex; align-items: center; justify-content: space-between;">
                    <div style="display: flex; align-items: center; gap: 6px;">
                      <span style="width: 14px; height: 10px; border-radius: 2px; background: rgba(180, 0, 0, 0.85); border: 1px solid #7f1d1d;"></span>
                      <span style="font-weight: 600; color: #991b1b;">Crítica (≥ 1.0E-08)</span>
                    </div>
                  </div>
                  <div style="display: flex; align-items: center; justify-content: space-between;">
                    <div style="display: flex; align-items: center; gap: 6px;">
                      <span style="width: 14px; height: 10px; border-radius: 2px; background: rgba(255, 0, 0, 0.80); border: 1px solid #dc2626;"></span>
                      <span style="font-weight: 600; color: #b91c1c;">Muy Alta (≥ 3.2E-09)</span>
                    </div>
                  </div>
                  <div style="display: flex; align-items: center; justify-content: space-between;">
                    <div style="display: flex; align-items: center; gap: 6px;">
                      <span style="width: 14px; height: 10px; border-radius: 2px; background: rgba(255, 140, 0, 0.75); border: 1px solid #ea580c;"></span>
                      <span style="font-weight: 600; color: #c2410c;">Alta (≥ 1.0E-09)</span>
                    </div>
                  </div>
                  <div style="display: flex; align-items: center; justify-content: space-between;">
                    <div style="display: flex; align-items: center; gap: 6px;">
                      <span style="width: 14px; height: 10px; border-radius: 2px; background: rgba(255, 230, 0, 0.70); border: 1px solid #ca8a04;"></span>
                      <span style="font-weight: 600; color: #854d0e;">Moderada (≥ 3.2E-10)</span>
                    </div>
                  </div>
                  <div style="display: flex; align-items: center; justify-content: space-between;">
                    <div style="display: flex; align-items: center; gap: 6px;">
                      <span style="width: 14px; height: 10px; border-radius: 2px; background: rgba(0, 100, 255, 0.65); border: 1px solid #1d4ed8;"></span>
                      <span style="font-weight: 600; color: #1e40af;">Baja (≥ 1.0E-10)</span>
                    </div>
                  </div>
                  <div style="display: flex; align-items: center; justify-content: space-between;">
                    <div style="display: flex; align-items: center; gap: 6px;">
                      <span style="width: 14px; height: 10px; border-radius: 2px; background: rgba(0, 220, 0, 0.60); border: 1px solid #15803d;"></span>
                      <span style="font-weight: 600; color: #166534;">Periférica (≥ 3.2E-11)</span>
                    </div>
                  </div>
                `
              }

              legendDiv.innerHTML = `
                <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; border-bottom: 1px solid #e2e8f0; padding-bottom: 5px;">
                  <span style="font-size: 10.5px; font-weight: 700; color: #0f172a; text-transform: uppercase; letter-spacing: 0.3px;">Dispersión de Humo</span>
                  <span style="font-size: 9.5px; color: #64748b; font-weight: 600;">${unit}</span>
                </div>
                <div style="display: flex; flex-direction: column; gap: 4px; font-size: 10px;">
                  ${levelsHtml}
                </div>
                <div style="margin-top: 8px; padding-top: 5px; border-top: 1px solid #f1f5f9; display: flex; justify-content: space-between; align-items: center; font-size: 9px; color: #64748b;">
                  <span><b>Pico Máx:</b> ${maxConc}</span>
                  <span>NOAA HYSPLIT</span>
                </div>
              `
            } else {
              legendDiv.innerHTML = `
                <!-- Encabezado Cartográfico Oficial -->
                <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; border-bottom: 1px solid #e2e8f0; padding-bottom: 5px;">
                  <span style="font-size: 10.5px; font-weight: 700; color: #0f172a; text-transform: uppercase; letter-spacing: 0.3px;">Altitud de Trayectoria</span>
                  <span style="font-size: 9.5px; color: #64748b; font-weight: 600;">m AGL</span>
                </div>

                <!-- Barra Cartográfica de Escala y Niveles -->
                <div style="display: flex; align-items: stretch; gap: 10px;">
                  <!-- Barra vertical continua con ticks -->
                  <div style="display: flex; position: relative;">
                    <div style="
                      width: 12px;
                      height: 120px;
                      border-radius: 2px;
                      border: 1px solid #94a3b8;
                      background: linear-gradient(to top, #0891b2 0%, #16a34a 25%, #ca8a04 50%, #ea580c 75%, #9333ea 100%);
                    "></div>
                    <!-- Ticks cartográficos -->
                    <div style="display: flex; flex-direction: column; justify-content: space-between; height: 120px; margin-left: 2px;">
                      <span style="width: 4px; height: 1px; background: #64748b;"></span>
                      <span style="width: 4px; height: 1px; background: #64748b;"></span>
                      <span style="width: 4px; height: 1px; background: #64748b;"></span>
                      <span style="width: 4px; height: 1px; background: #64748b;"></span>
                      <span style="width: 4px; height: 1px; background: #64748b;"></span>
                    </div>
                  </div>

                  <!-- Etiquetas de Estratos Altitudinales -->
                  <div style="display: flex; flex-direction: column; justify-content: space-between; height: 120px; font-size: 10px; flex: 1;">
                    <div style="display: flex; justify-content: space-between; align-items: baseline;">
                      <span style="font-weight: 700; color: #9333ea; font-variant-numeric: tabular-nums;">&ge; 3200</span>
                      <span style="color: #64748b; font-size: 9.5px;">Troposfera Alta</span>
                    </div>
                    <div style="display: flex; justify-content: space-between; align-items: baseline;">
                      <span style="font-weight: 700; color: #ea580c; font-variant-numeric: tabular-nums;">2200</span>
                      <span style="color: #64748b; font-size: 9.5px;">Troposfera Media</span>
                    </div>
                    <div style="display: flex; justify-content: space-between; align-items: baseline;">
                      <span style="font-weight: 700; color: #ca8a04; font-variant-numeric: tabular-nums;">1200</span>
                      <span style="color: #64748b; font-size: 9.5px;">Capa de Mezcla</span>
                    </div>
                    <div style="display: flex; justify-content: space-between; align-items: baseline;">
                      <span style="font-weight: 700; color: #16a34a; font-variant-numeric: tabular-nums;">500</span>
                      <span style="color: #64748b; font-size: 9.5px;">Capa Límite (PBL)</span>
                    </div>
                    <div style="display: flex; justify-content: space-between; align-items: baseline;">
                      <span style="font-weight: 700; color: #0891b2; font-variant-numeric: tabular-nums;">0</span>
                      <span style="color: #64748b; font-size: 9.5px;">Superficie</span>
                    </div>
                  </div>
                </div>

                <!-- Pie de la leyenda -->
                <div style="margin-top: 8px; padding-top: 4px; border-top: 1px solid #f1f5f9; display: flex; justify-content: space-between; align-items: center; font-size: 9px; color: #94a3b8;">
                  <span>HYSPLIT hyts_std</span>
                  <span>NOAA ARL / IDEAM</span>
                </div>
              `
            }
            jimuMapView.view.ui.add(legendDiv, 'bottom-left')
            altitudeLegendRef.current = legendDiv
          }

          // Centrar y enfocar automáticamente el mapa abarcando la trayectoria completa
          if (geometriesToZoom.length > 0) {
            jimuMapView.view.goTo(geometriesToZoom, { duration: 1200 }).catch(() => {})
          }

          window.parent.postMessage({
            source: 'ARCGIS_EXB',
            action: 'HYSPLIT_TRAJECTORY_LOADED',
            success: true,
            featuresCount: geojson.features.length
          }, '*')
          break
        }

        // Limpiar capas de HYSPLIT y detener animación
        case 'CLEAR_HYSPLIT': {
          if (animFrameIdRef.current) {
            cancelAnimationFrame(animFrameIdRef.current)
            animFrameIdRef.current = null
          }
          if (altitudeLegendRef.current && jimuMapView?.view?.ui) {
            try {
              jimuMapView.view.ui.remove(altitudeLegendRef.current)
            } catch (_) {}
            altitudeLegendRef.current = null
          }
          const animLayer = jimuMapView.view.map.findLayerById('aerovision-hysplit-animation') as GraphicsLayer
          if (animLayer) {
            animLayer.removeAll()
          }
          const hysplitLayer = jimuMapView.view.map.findLayerById('aerovision-hysplit-trajectories') as GraphicsLayer
          if (hysplitLayer) {
            hysplitLayer.removeAll()
          }
          const munLayer = jimuMapView.view.map.findLayerById('aerovision-hysplit-municipalities') as GraphicsLayer
          if (munLayer) {
            munLayer.removeAll()
          }
          break
        }

        // Filtro de capa por slider
        case 'UPDATE_SLIDER_FILTER': {
          const { layerId, field, value, operator } = data
          const op = operator || '>='

          if (layerId) {
            const layer = jimuMapView.view.map.findLayerById(layerId) as any
            if (layer && 'definitionExpression' in layer) {
              layer.definitionExpression = `${field} ${op} ${value}`
            }
          }
          break
        }

        // RESALTAR Y SOMBREADO DE SILUETA DEPARTAMENTAL
        case 'HIGHLIGHT_DEPARTMENT': {
          const rings = data.rings
          const deptName = data.name || 'Departamento'
          console.log('[AeroVision Bridge] HIGHLIGHT_DEPARTMENT recibido:', deptName, rings ? rings.length : 0)

          let deptLayer = jimuMapView.view.map.findLayerById('aerovision-department-silhouette') as GraphicsLayer
          if (!deptLayer) {
            deptLayer = new GraphicsLayer({
              id: 'aerovision-department-silhouette',
              title: 'Silueta Departamental Seleccionada'
            })
            // Insertar detrás de la capa de trayectorias si existe
            const trajLayer = jimuMapView.view.map.findLayerById('aerovision-hysplit-trajectories')
            if (trajLayer) {
              const idx = jimuMapView.view.map.layers.indexOf(trajLayer)
              jimuMapView.view.map.add(deptLayer, Math.max(0, idx))
            } else {
              jimuMapView.view.map.add(deptLayer)
            }
          }
          deptLayer.removeAll()

          if (rings && rings.length > 0) {
            const polygon = new Polygon({
              rings: rings,
              spatialReference: { wkid: 4326 }
            })

            // Delimitación cartográfica oficial del departamento
            const deptGraphic = new Graphic({
              geometry: polygon,
              symbol: {
                type: 'simple-fill',
                color: [14, 116, 144, 0.08], // Relleno sutil institucional
                outline: {
                  color: [14, 116, 144, 0.88], // Línea nítida azul marino
                  width: 1.8,
                  style: 'solid'
                }
              },
              attributes: {
                title: `División Departamental: ${deptName}`,
                departamento: deptName,
                jurisdiccion: 'Marco Geoestadístico Nacional - DANE / IGAC'
              },
              popupTemplate: {
                title: '{title}',
                content: '<b>Departamento:</b> {departamento}<br/><b>Jurisdicción:</b> {jurisdiccion}'
              }
            })

            deptLayer.add(deptGraphic)

            // Centrar y encuadrar suavemente la vista en el departamento
            if (polygon.extent) {
              jimuMapView.view.goTo(polygon.extent.expand(1.2), { duration: 900 }).catch(() => {})
            }
          }
          break
        }

        case 'CLEAR_DEPARTMENT_HIGHLIGHT': {
          const deptLayer = jimuMapView.view.map.findLayerById('aerovision-department-silhouette') as GraphicsLayer
          if (deptLayer) {
            deptLayer.removeAll()
          }
          const munLayer = jimuMapView.view.map.findLayerById('aerovision-hysplit-municipalities') as GraphicsLayer
          if (munLayer) {
            munLayer.removeAll()
          }
          break
        }

        // Limpiar gráficos y restablecer mediciones
        case 'CLEAR_GRAPHICS': {
          graphicsLayerRef.current?.removeAll()
          const deptLayer = jimuMapView.view.map.findLayerById('aerovision-department-silhouette') as GraphicsLayer
          if (deptLayer) {
            deptLayer.removeAll()
          }
          const munLayer = jimuMapView.view.map.findLayerById('aerovision-hysplit-municipalities') as GraphicsLayer
          if (munLayer) {
            munLayer.removeAll()
          }
          isMeasuringRef.current = false
          pointA_Ref.current = null
          tempMarkerA_Ref.current = null
          if (jimuMapView?.view?.container) {
            jimuMapView.view.container.style.cursor = 'default'
          }
          if (jimuMapView?.view?.popup) {
            jimuMapView.view.popup.autoOpenEnabled = true
          }
          break
        }

        // CONSULTA DE COORDENADAS DESDE EL WEBMAP O GEOLOCATOR OFICIAL DE ARCGIS
        case 'QUERY_FEATURE_COORDINATES': {
          const name = String(data.name || '').trim()
          const department = String(data.department || '').trim()
          const queryType = String(data.queryType || (department ? 'MUNICIPALITY' : 'DEPARTMENT'))

          if (!name) break
          console.log('[AeroVision Bridge] QUERY_FEATURE_COORDINATES:', queryType, name, department)

          const cleanStr = (s: string) => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toUpperCase().replace(/'/g, "''")
          const targetName = cleanStr(name)
          const targetDept = cleanStr(department)

          const allLayers = jimuMapView.view.map.layers.toArray()
          const candidateLayers = allLayers.filter((l: any) =>
            l.type === 'feature' && (queryType === 'DEPARTMENT'
              ? /depart|dpto|divipola|limites/i.test(`${l.title || ''} ${l.id || ''}`)
              : /municip|mpio|ciudades|divipola/i.test(`${l.title || ''} ${l.id || ''}`))
          )

          const sendResult = (lat: number, lng: number, geom?: any) => {
            const pt = new Point({
              latitude: Number(lat),
              longitude: Number(lng),
              spatialReference: { wkid: 4326 }
            })

            const isDept = queryType === 'DEPARTMENT'

            // Capa dedicada para la silueta iluminada
            let deptLayer = jimuMapView.view.map.findLayerById('aerovision-department-silhouette') as GraphicsLayer
            if (!deptLayer) {
              deptLayer = new GraphicsLayer({
                id: 'aerovision-department-silhouette',
                title: 'Silueta Territorial Seleccionada'
              })
              const trajLayer = jimuMapView.view.map.findLayerById('aerovision-hysplit-trajectories')
              if (trajLayer) {
                const idx = jimuMapView.view.map.layers.indexOf(trajLayer)
                jimuMapView.view.map.add(deptLayer, Math.max(0, idx))
              } else {
                jimuMapView.view.map.add(deptLayer)
              }
            }
            deptLayer.removeAll()

            // Limpiar marcadores previos de selección territorial para garantizar exactamente 1 punto activo
            graphicsLayerRef.current?.removeAll()

            if (geom && geom.type === 'polygon') {
              // 1. Resplandor / Halo luminoso exterior
              const glowGraphic = new Graphic({
                geometry: geom,
                symbol: {
                  type: 'simple-fill',
                  color: isDept ? [14, 165, 233, 0.16] : [245, 158, 11, 0.20],
                  outline: {
                    color: isDept ? [56, 189, 248, 0.55] : [251, 191, 36, 0.55],
                    width: 5.0,
                    style: 'solid'
                  }
                }
              })
              deptLayer.add(glowGraphic)

              // 2. Línea perimetral nítida y brillante institucional
              const borderGraphic = new Graphic({
                geometry: geom,
                symbol: {
                  type: 'simple-fill',
                  color: [0, 0, 0, 0],
                  outline: {
                    color: isDept ? [14, 165, 233, 0.98] : [245, 158, 11, 0.98],
                    width: 2.2,
                    style: 'solid'
                  }
                },
                attributes: {
                  title: `${isDept ? 'Departamento' : 'Municipio'}: ${name}`,
                  jurisdiccion: isDept ? 'Marco Geoestadístico Nacional - DANE / IGAC' : `Municipio de ${department || 'Colombia'}`
                },
                popupTemplate: {
                  title: '{title}',
                  content: '<b>Jurisdicción:</b> {jurisdiccion}'
                }
              })
              deptLayer.add(borderGraphic)

              // 3. Marcador focal en el centroide oficial
              const centroidMarker = new Graphic({
                geometry: pt,
                symbol: {
                  type: 'simple-marker',
                  color: isDept ? [14, 165, 233, 1] : [245, 158, 11, 1],
                  size: 11,
                  outline: { color: [255, 255, 255], width: 2 }
                },
                attributes: {
                  title: `Centroide: ${name}`,
                  description: department || (isDept ? 'Departamento' : 'Municipio')
                }
              })
              graphicsLayerRef.current?.add(centroidMarker)

              if (geom.extent) {
                jimuMapView.view.goTo(geom.extent.expand(1.22), { duration: 900 }).catch(() => {
                  jimuMapView.view.goTo({ target: pt, zoom: isDept ? 8 : 12 })
                })
              } else {
                jimuMapView.view.goTo({ target: pt, zoom: isDept ? 8 : 12 })
              }
            } else {
              // Marcador único si aún no se ha obtenido el polígono
              const marker = new Graphic({
                geometry: pt,
                symbol: {
                  type: 'simple-marker',
                  color: isDept ? [14, 165, 233, 0.95] : [245, 158, 11, 0.95],
                  size: 11,
                  outline: { color: [255, 255, 255], width: 2 }
                },
                attributes: {
                  title: isDept ? `Centroide: ${name}` : name,
                  description: department || 'Ubicación seleccionada'
                }
              })
              graphicsLayerRef.current?.add(marker)

              jimuMapView.view.goTo({
                target: pt,
                zoom: isDept ? 8 : 12
              }, { duration: 900 }).catch(() => {
                if (jimuMapView?.view) {
                  jimuMapView.view.center = pt
                  jimuMapView.view.zoom = isDept ? 8 : 12
                }
              })
            }

            window.parent.postMessage({
              source: 'ARCGIS_EXB',
              action: 'FEATURE_COORDINATES_RESULT',
              success: true,
              queryType,
              name,
              department,
              lat,
              lng
            }, '*')
          }

          let alreadyDispatched = false

          // Si es departamento y está en el catálogo oficial de centroides, activar centrado inmediato
          if (queryType === 'DEPARTMENT' && COLOMBIA_DEPT_CENTROIDS[targetName]) {
            const c = COLOMBIA_DEPT_CENTROIDS[targetName]
            sendResult(c.lat, c.lng)
            alreadyDispatched = true
          }

          // Consulta en capas operacionales locales del WebMap
          const tryQueryLayers = async (): Promise<boolean> => {
            for (const layer of candidateLayers) {
              if (typeof (layer as any).queryFeatures === 'function') {
                try {
                  const q = (layer as any).createQuery()
                  q.returnGeometry = true
                  q.outSpatialReference = { wkid: 4326 }
                  q.where = `UPPER(NOMBRE) LIKE '%${targetName}%' OR UPPER(NOM_MUNICI) LIKE '%${targetName}%' OR UPPER(MPIO_CNMBR) LIKE '%${targetName}%' OR UPPER(NOMBRE_MPI) LIKE '%${targetName}%' OR UPPER(NOMBRE_DPT) LIKE '%${targetName}%' OR UPPER(DPTO_CNMBR) LIKE '%${targetName}%'`
                  const res = await (layer as any).queryFeatures(q)
                  if (res?.features?.length > 0) {
                    const feat = res.features[0]
                    const geom = feat.geometry
                    let lat = 0
                    let lng = 0
                    if (geom.type === 'point') {
                      lat = geom.latitude ?? geom.y
                      lng = geom.longitude ?? geom.x
                    } else if (geom.centroid) {
                      lat = geom.centroid.latitude ?? geom.centroid.y
                      lng = geom.centroid.longitude ?? geom.centroid.x
                    } else if (geom.extent) {
                      const c = geom.extent.center
                      lat = c.latitude ?? c.y
                      lng = c.longitude ?? c.x
                    }
                    if (lat && lng) {
                      sendResult(lat, lng, geom)
                      return true
                    }
                  }
                } catch (e) {
                  console.warn('[AeroVision Bridge] Error querying local map layer:', e)
                }
              }
            }
            return false
          }

          // Consulta a FeatureServers oficiales de Colombia para iluminar la silueta poligonal
          const fetchOfficialPolygon = async (): Promise<boolean> => {
            const isDept = queryType === 'DEPARTMENT'
            let serviceUrl = ''

            const stem = name.trim().split(/[\s,]+/)[0].normalize('NFD').replace(/[\u0300-\u036f]/g, '').substring(0, 5)
            const cleanTarget = targetName.replace(/'/g, "''")

            if (isDept) {
              serviceUrl = `https://services2.arcgis.com/nBgFvSzxargFHWca/arcgis/rest/services/Departamentos_Colombia/FeatureServer/0/query?where=UPPER(DEP_NOMBRE)+LIKE+'%25${encodeURIComponent(cleanTarget)}%25'+OR+DEP_NOMBRE+LIKE+'${encodeURIComponent(stem)}%25'&returnGeometry=true&outSR=4326&f=json`
            } else {
              const deptStem = department ? department.trim().split(/[\s,]+/)[0].normalize('NFD').replace(/[\u0300-\u036f]/g, '').substring(0, 5) : ''
              const deptFilter = deptStem ? `+AND+(UPPER(Depto)+LIKE+'%25${encodeURIComponent(targetDept)}%25'+OR+Depto+LIKE+'${encodeURIComponent(deptStem)}%25')` : ''
              serviceUrl = `https://services7.arcgis.com/e2M5JRjf6HcmygSb/arcgis/rest/services/Municipios_Distritos_y_Areas_no_municipalizadas_de_Colombia/FeatureServer/0/query?where=(UPPER(MpNombre)+LIKE+'%25${encodeURIComponent(cleanTarget)}%25'+OR+MpNombre+LIKE+'${encodeURIComponent(stem)}%25')${deptFilter}&returnGeometry=true&outSR=4326&f=json`
            }

            try {
              const resp = await fetch(serviceUrl)
              const dataFs = await resp.json()
              if (dataFs?.features?.length > 0) {
                const feat = dataFs.features[0]
                if (feat.geometry?.rings?.length > 0) {
                  const poly = new Polygon({
                    rings: feat.geometry.rings,
                    spatialReference: { wkid: 4326 }
                  })
                  let lat = 0
                  let lng = 0
                  if (poly.centroid) {
                    lat = poly.centroid.latitude ?? poly.centroid.y
                    lng = poly.centroid.longitude ?? poly.centroid.x
                  } else if (poly.extent) {
                    const c = poly.extent.center
                    lat = c.latitude ?? c.y
                    lng = c.longitude ?? c.x
                  }
                  sendResult(lat || (isDept ? COLOMBIA_DEPT_CENTROIDS[targetName]?.lat : 0), lng || (isDept ? COLOMBIA_DEPT_CENTROIDS[targetName]?.lng : 0), poly)
                  return true
                }
              }
            } catch (err) {
              console.warn('[AeroVision Bridge] Error fetching official polygon from FeatureServer:', err)
            }
            return false
          }

          tryQueryLayers().then(async (foundInLayer) => {
            if (foundInLayer) return

            const foundPolygon = await fetchOfficialPolygon()
            if (foundPolygon || alreadyDispatched) return

            // Fallback final a Esri World Geocoding Service (oficial para Colombia)
            const singleLine = department ? `${name}, ${department}, Colombia` : `${name}, Colombia`
            const geocodeUrl = `https://geocode.arcgis.com/arcgis/rest/services/World/GeocodeServer/findAddressCandidates?SingleLine=${encodeURIComponent(singleLine)}&countryCode=COL&maxLocations=1&f=json`

            fetch(geocodeUrl)
              .then(res => res.json())
              .then(dataGeo => {
                if (dataGeo?.candidates?.length > 0) {
                  const top = dataGeo.candidates[0]
                  const lat = top.location.y
                  const lng = top.location.x
                  sendResult(lat, lng)
                } else {
                  console.warn('[AeroVision Bridge] No coordinates found via Geocoder for:', singleLine)
                  window.parent.postMessage({
                    source: 'ARCGIS_EXB',
                    action: 'FEATURE_COORDINATES_RESULT',
                    success: false,
                    queryType,
                    name,
                    department
                  }, '*')
                }
              })
              .catch(err => {
                console.error('[AeroVision Bridge] Geocoder fetch error:', err)
                window.parent.postMessage({
                  source: 'ARCGIS_EXB',
                  action: 'FEATURE_COORDINATES_RESULT',
                  success: false,
                  queryType,
                  name,
                  department
                }, '*')
              })
          })

          break
        }

        // Centrar y zoom
        case 'GO_TO': {
          if (data.lat !== undefined && data.lng !== undefined) {
            const pt = new Point({
              latitude: Number(data.lat),
              longitude: Number(data.lng),
              spatialReference: { wkid: 4326 }
            })
            jimuMapView.view.goTo({
              target: pt,
              zoom: data.zoom || 8
            }, { duration: 900 }).catch(() => {
              if (jimuMapView?.view) {
                jimuMapView.view.center = pt
                jimuMapView.view.zoom = data.zoom || 8
              }
            })
          }
          break
        }
      }
    }

    window.addEventListener('message', handleMessage)

    return () => {
      clickHandle.remove()
      window.removeEventListener('message', handleMessage)
      if (animFrameIdRef.current) {
        cancelAnimationFrame(animFrameIdRef.current)
        animFrameIdRef.current = null
      }
      if (firmsPollRef.current) {
        window.clearInterval(firmsPollRef.current)
        firmsPollRef.current = null
      }
      if (firmsLegendRef.current && jimuMapView?.view?.ui) {
        try { jimuMapView.view.ui.remove(firmsLegendRef.current) } catch (_) {}
        firmsLegendRef.current = null
      }
      if (altitudeLegendRef.current && jimuMapView?.view?.ui) {
        try {
          jimuMapView.view.ui.remove(altitudeLegendRef.current)
        } catch (_) {}
        altitudeLegendRef.current = null
      }
    }
  }, [jimuMapView, props.config])

  let activeMapWidgetId = props.useMapWidgetIds?.[0]
  if (!activeMapWidgetId) {
    try {
      const allWidgets = getAppStore()?.getState()?.appConfig?.widgets
      if (allWidgets) {
        for (const wId in allWidgets) {
          if (allWidgets[wId]?.uri === 'widgets/arcgis/arcgis-map/') {
            activeMapWidgetId = wId
            break
          }
        }
      }
    } catch (e) {
      console.warn('[AeroVision Bridge] Failed to auto-detect map widget:', e)
    }
  }

  const hasMap = !!activeMapWidgetId

  return (
    <div style={{ display: 'none' }}>
      {hasMap && (
        <JimuMapViewComponent
          useMapWidgetId={activeMapWidgetId}
          onActiveViewChange={activeViewChangeHandler}
        />
      )}
    </div>
  )
}
