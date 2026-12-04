import { type ImmutableObject } from 'jimu-core'

export interface Config {
  autoZoomOnMarker?: boolean
}

export type IMConfig = ImmutableObject<Config>
