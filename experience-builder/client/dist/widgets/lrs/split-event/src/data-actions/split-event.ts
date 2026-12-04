import {
  AbstractDataAction,
  type DataRecordSet,
  MutableStoreManager,
  DataLevel,
  getAppStore,
  DataSourceStatus,
  type ImmutableObject,
  DataSourceTypes,
  Immutable,
  type FeatureLayerDataSource
} from 'jimu-core'
import {
  isDefined,
  type EventInfo,
  LrsLayerType,
  findEventInfoFromMapViewsConfigAndEventDS,
  getEventInfoFromLrsFeatureUrl
} from 'widgets/shared-code/lrs'

export default class ExportJson extends AbstractDataAction {
  async isSupported (dataSets: DataRecordSet[], dataLevel: DataLevel): Promise<boolean> {
    if (!dataSets || dataSets.length > 1) {
      return Promise.resolve(false)
    }

    // Don't show data action if less than two records are selected
    const dataSet = dataSets[0]
    if (dataSet.records.length !== 1) {
      return Promise.resolve(false)
    }

    const { dataSource, records } = dataSet
    const typeIsLayer = dataSource.type === DataSourceTypes.FeatureLayer || dataSource.type === DataSourceTypes.SceneLayer
    const isDataSourceSet = dataSource.isDataSourceSet()
    const notRecordLevel = dataLevel !== DataLevel.Records
    const recordIsEmpty = dataLevel === DataLevel.Records && records?.length === 0
    const notInConfigAndNotLayer = !dataSource.isInAppConfig() && !typeIsLayer
    if (isDataSourceSet || notRecordLevel || recordIsEmpty || notInConfigAndNotLayer) {
      return Promise.resolve(false)
    }

    //Don't support if dataSource is not valid or notReady
    if (!dataSource || dataSource.getStatus() === DataSourceStatus.NotReady) {
      return Promise.resolve(false)
    }

    const ds = dataSource as FeatureLayerDataSource
    if (!isDefined(ds)) {
      return Promise.resolve(false)
    }

    if (!this.widgetId) {
      return Promise.resolve(false)
    }

    const appConfig = getAppConfig()
    const widgetJson = appConfig?.widgets?.[this.widgetId]

    // check if the network datasource is registered as a datasouce in the associated LRS widget
    let eventInfo: ImmutableObject<EventInfo>
    let selectedLrsLayer
    widgetJson.config.lrsLayers.forEach((lrsLayer: any) => {
      if (lrsLayer.id === ds.id) {
        selectedLrsLayer = lrsLayer
        eventInfo = lrsLayer.eventInfo
      }
    })

    if (!isDefined(eventInfo)) {
      const mapViewsConfig = widgetJson.config.mapViewsConfig
      for (const mapId in mapViewsConfig) {
        if (mapViewsConfig[mapId].lrsLayers) {
          for (const lrsLayer of mapViewsConfig[mapId].lrsLayers) {
            if (lrsLayer.id === ds.id) {
              selectedLrsLayer = lrsLayer
              eventInfo = lrsLayer.eventInfo
            }
          }
        }
      }
    }
    if (!isDefined(eventInfo)) {
      const datasources = dataSet.dataSource?.dataSourceManager?.getDataSources()
      if (isDefined(datasources)) {
        const eventDSLayerId = Number((dataSource as FeatureLayerDataSource).layerId)
        if (datasources[dataSource.id]) {
          const ds = datasources[dataSource.id]
          if (Number(ds.getDataSourceJson().layerId) === eventDSLayerId) {
            if (isDefined(ds.getDataSourceJson().url)) {
              eventInfo = await getEventInfoFromLrsFeatureUrl(ds, this.widgetId)
            }
          }
        }
      }
    }

    if (isDefined(selectedLrsLayer) && selectedLrsLayer.layerType === LrsLayerType.Network) {
      return Promise.resolve(false)
    }
    if (!eventInfo) {
      return Promise.resolve(false)
    }
    return Promise.resolve(true)
  }
  async onExecute (dataSets: DataRecordSet[], dataLevel: DataLevel): Promise<boolean> {
    const dataSet = dataSets[0]
    const ds = dataSet.dataSource as FeatureLayerDataSource
    const appConfig = getAppConfig()
    const widgetJson = appConfig?.widgets?.[this.widgetId]
    let lrsLayerFound
    // check if the network datasource is registered as a datasouce in the associated widget
    widgetJson.config.lrsLayers.forEach((lrsLayer: any) => {
      if (lrsLayer.id === ds.id) {
        lrsLayerFound = lrsLayer
      }
    })

    if (!isDefined(lrsLayerFound)) {
      const mapViewsConfig = widgetJson.config.mapViewsConfig
      const eventDS = dataSet.dataSource
      lrsLayerFound = findEventInfoFromMapViewsConfigAndEventDS(mapViewsConfig, eventDS)
    }

    let eventInfo: ImmutableObject<EventInfo>
    if (!isDefined(lrsLayerFound)) {
      const datasources = dataSet.dataSource?.dataSourceManager?.getDataSources()
      if (isDefined(datasources)) {
        const eventDSLayerId = Number((dataSet.dataSource as FeatureLayerDataSource).layerId)
        if (datasources[dataSet.dataSource.id]) {
          const ds = datasources[dataSet.dataSource.id]
          if (Number(ds.getDataSourceJson().layerId) === eventDSLayerId) {
            if (isDefined(ds.getDataSourceJson().url)) {
              eventInfo = await getEventInfoFromLrsFeatureUrl(ds, this.widgetId)
            }
          }
        }
      }
    }

    setTimeout(() => {
      if (isDefined(lrsLayerFound)) {
        MutableStoreManager.getInstance().updateStateValue(this.widgetId, 'selectedEventLyr', Immutable(lrsLayerFound))
      } else {
        MutableStoreManager.getInstance().updateStateValue(this.widgetId, 'selectedEventDataSource', dataSet.dataSource)
      }
      const record = dataSet.records[0]
      const data = record.getData()
      MutableStoreManager.getInstance().updateStateValue(this.widgetId, 'selectedEventObjectId', data[dataSet.dataSource.getSchema().idField])

      if (isDefined(lrsLayerFound)) {
        MutableStoreManager.getInstance().updateStateValue(this.widgetId, 'selectedEventRouteId', data[lrsLayerFound.eventInfo.routeIdFieldName])
        MutableStoreManager.getInstance().updateStateValue(this.widgetId, 'selectedEventFromDate', new Date(data[lrsLayerFound.eventInfo.fromDateFieldName]))
      } else if (isDefined(eventInfo)) {
        MutableStoreManager.getInstance().updateStateValue(this.widgetId, 'selectedEventParentNetworkId', eventInfo.parentNetworkId)
        MutableStoreManager.getInstance().updateStateValue(this.widgetId, 'selectedEventRouteId', data[eventInfo.routeIdFieldName])
        MutableStoreManager.getInstance().updateStateValue(this.widgetId, 'selectedEventFromDate', new Date(data[eventInfo.fromDateFieldName]))
      }
    }, 1000)
    return Promise.resolve(true)
  }
}

//get the whole app config
function getAppConfig () {
  return window.jimuConfig.isBuilder ? getAppStore().getState()?.appStateInBuilder?.appConfig : getAppStore().getState()?.appConfig
}
