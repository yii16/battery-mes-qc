import { init, use } from 'echarts/core'
import { PieChart } from 'echarts/charts'
import {
  TooltipComponent,
  LegendComponent
} from 'echarts/components'
import { LabelLayout } from 'echarts/features'
import { CanvasRenderer } from 'echarts/renderers'

use([
  PieChart,
  TooltipComponent,
  LegendComponent,
  LabelLayout,
  CanvasRenderer
])

export { init }