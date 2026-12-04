import { React } from 'jimu-core'
import { type AllWidgetSettingProps } from 'jimu-for-builder'
import { MapWidgetSelector, SettingSection, SettingRow } from 'jimu-ui/advanced/setting-components'
import { Switch } from 'jimu-ui'
import type { IMConfig } from '../config'
import defaultI18nMessages from './translations/default'
import { FormattedMessage, css } from 'jimu-core'

export default function Setting (props: AllWidgetSettingProps<IMConfig>) {
  const onMapWidgetSelected = (useMapWidgetIds: string[]) => {
    props.onSettingChange({
      id: props.id,
      useMapWidgetIds: useMapWidgetIds
    })
  }

  const onAutoZoomChange = (evt: React.ChangeEvent<HTMLInputElement>) => {
    props.onSettingChange({
      id: props.id,
      config: props.config.set('autoZoomOnMarker', evt.currentTarget.checked)
    })
  }

  const style = css`
    .widget-setting-aerovision-bridge {
      padding: 12px;
    }
  `

  return (
    <div css={style}>
      <div className="widget-setting-aerovision-bridge">
        <SettingSection
          title={props.intl.formatMessage({
            id: 'selectMapWidget',
            defaultMessage: defaultI18nMessages.selectMapWidget
          })}
        >
          <SettingRow>
            <MapWidgetSelector
              onSelect={onMapWidgetSelected}
              useMapWidgetIds={props.useMapWidgetIds}
            />
          </SettingRow>
        </SettingSection>

        <SettingSection
          title={props.intl.formatMessage({
            id: 'settings',
            defaultMessage: defaultI18nMessages.settings
          })}
        >
          <SettingRow label={<FormattedMessage id="autoZoom" defaultMessage={defaultI18nMessages.autoZoom} />}>
            <Switch
              checked={props.config?.autoZoomOnMarker ?? true}
              onChange={onAutoZoomChange}
            />
          </SettingRow>
        </SettingSection>
      </div>
    </div>
  )
}
