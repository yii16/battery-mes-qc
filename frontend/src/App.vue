<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts'

// Mock 数据：后续替换成后端接口返回的数据。
// 当前约定：capacity 单位为 mAh，resistance 单位为 Ω。
const dashboardData = ref({
  totalOutput: 100000,
  passRate: 96.98,
  defectRate: 2.35,
  grades: [
    { name: "A级", value: 48110 },
    { name: "B级", value: 48870 },
    { name: "C级", value: 670 },
    { name: "废品", value: 2350 }
  ],
  // 注意：表格明细数据 A 还没给你，这里我们保留之前的 Mock 占位
  results: [
    { cellCode: "FC-BATCH001-0001", capacity: 3050.2, resistance: 0.0121, grade: "A级" },
    { cellCode: "FC-BATCH001-0002", capacity: 2850.1, resistance: 0.0185, grade: "B级" },
    { cellCode: "FC-BATCH001-0003", capacity: 2600.5, resistance: 0.0260, grade: "C级" },
    { cellCode: "FC-BATCH001-0004", capacity: 3080.7, resistance: 0.0118, grade: "A级" },
    { cellCode: "FC-BATCH001-0005", capacity: 2750.3, resistance: 0.0192, grade: "B级" }
  ]
})


const gradeColors = {
  'A级': '#10b981',
  'B级': '#3b82f6',
  'C级': '#f59e0b',
  '废品': '#ef4444'
}

const chartRef = ref(null)
let chart = null
let resizeObserver = null

// 汇总来自完整的档位统计，不从下面的示例明细计算。
const totalOutput = computed(() =>
  dashboardData.value.grades.reduce((total, item) => total + item.value, 0)
)

function calculateGradeRate(grade) {
  if (totalOutput.value === 0) return null

  const count = dashboardData.value.grades
    .filter((item) => item.name === grade)
    .reduce((total, item) => total + item.value, 0)

  return (count / totalOutput.value) * 100
}

const gradeARate = computed(() => calculateGradeRate('A级'))
const defectRate = computed(() => calculateGradeRate('废品'))
const hasChartData = computed(() => totalOutput.value > 0)

const integerFormatter = new Intl.NumberFormat('zh-CN')

function formatNumber(value, digits = 1) {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    return '—'
  }

  return value.toFixed(digits)
}

function formatPercent(value) {
  return value === null ? '—' : `${formatNumber(value)}%`
}

function formatResistance(value) {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    return '—'
  }

  // Ω → mΩ；如果后端直接返回 mΩ，请去掉乘以 1000。
  return formatNumber(value * 1000, 2)
}

function getGradeColor(grade) {
  return gradeColors[grade] ?? '#6b7280'
}

function updateChart() {
  if (!chart) return

  chart.setOption({
    tooltip: {
      trigger: 'item',
      formatter: '{b}<br/>{c} 个（{d}%）',
      confine: true
    },
    legend: {
      type: 'scroll',
      bottom: 0,
      left: 'center'
    },
    series: [
      {
        id: 'grade-distribution',
        name: '档位分布',
        type: 'pie',
        radius: ['38%', '65%'],
        center: ['50%', '44%'],
        avoidLabelOverlap: true,
        stillShowZeroSum: false,
        label: {
          show: false
        },
        emphasis: {
          label: {
            show: true,
            formatter: '{b}\n{d}%',
            fontSize: 16,
            fontWeight: 'bold'
          }
        },
        itemStyle: {
          borderRadius: 5,
          borderColor: '#fff',
          borderWidth: 2
        },
        data: dashboardData.value.grades.map((item) => ({
          name: item.name,
          value: item.value,
          itemStyle: {
            color: getGradeColor(item.name)
          }
        }))
      }
    ]
  })
}

function resizeChart() {
  chart?.resize()
}

onMounted(() => {
  if (!chartRef.value) return

  chart = echarts.init(chartRef.value)
  updateChart()

  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(resizeChart)
    resizeObserver.observe(chartRef.value)
  } else {
    window.addEventListener('resize', resizeChart)
  }
})

watch(
  () => dashboardData.value.grades,
  updateChart,
  { deep: true }
)

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  resizeObserver = null

  window.removeEventListener('resize', resizeChart)

  chart?.dispose()
  chart = null
})
</script>

<template>
  <main class="dashboard-page">
    <div class="dashboard-content">
      <header class="page-header">
        <div>
          <h1>新能源动力电池分选质检看板</h1>
          <p class="page-description">
            今日产出、档位分布与电芯分选结果
          </p>
        </div>
        <span class="mock-badge">Mock 演示数据</span>
      </header>

      <section class="cards" aria-label="今日统计">
        <article class="card">
          <h2 class="card-label">今日产出量</h2>
          <div class="card-value text-blue">
            {{ integerFormatter.format(totalOutput) }}
            <span class="card-unit">个</span>
          </div>
          <p class="card-description">各分选档位数量合计</p>
        </article>

        <article class="card">
          <h2 class="card-label">A级占比</h2>
          <div class="card-value text-green">
            {{ formatPercent(gradeARate) }}
          </div>
          <p class="card-description">A级数量 / 总产出量</p>
        </article>

        <article class="card">
          <h2 class="card-label">不良率</h2>
          <div class="card-value text-red">
            {{ formatPercent(defectRate) }}
          </div>
          <p class="card-description">当前按废品数量 / 总产出量计算</p>
        </article>
      </section>

      <section class="panel" aria-labelledby="chart-title">
        <div class="panel-header">
          <h2 id="chart-title">档位分布</h2>
          <span class="panel-description">今日分选汇总</span>
        </div>

        <div class="chart-wrapper">
          <div
            ref="chartRef"
            class="chart"
            role="img"
            aria-label="今日电芯档位分布饼图，具体数量见下方统计列表"
          ></div>

          <div v-if="!hasChartData" class="chart-empty">
            暂无档位统计数据
          </div>
        </div>

        <ul v-if="hasChartData" class="grade-summary" aria-label="档位数量">
          <li
            v-for="item in dashboardData.grades"
            :key="item.name"
            class="grade-summary-item"
          >
            <span
              class="grade-dot"
              :style="{ backgroundColor: getGradeColor(item.name) }"
              aria-hidden="true"
            ></span>
            <span>{{ item.name }}</span>
            <strong>{{ integerFormatter.format(item.value) }} 个</strong>
          </li>
        </ul>
      </section>

      <section class="panel" aria-labelledby="results-title">
        <div class="panel-header">
          <h2 id="results-title">电芯分选结果明细</h2>
          <span class="panel-description">
            展示 {{ dashboardData.results.length }} 条示例记录
          </span>
        </div>

        <div
          class="table-wrapper"
          role="region"
          aria-labelledby="results-title"
          tabindex="0"
        >
          <table>
            <thead>
              <tr>
                <th scope="col">电芯条码</th>
                <th scope="col" class="numeric">放电容量（mAh）</th>
                <th scope="col" class="numeric">内阻（mΩ）</th>
                <th scope="col">分选结果</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in dashboardData.results"
                :key="row.cellCode"
              >
                <td class="cell-code">{{ row.cellCode }}</td>
                <td class="numeric">{{ formatNumber(row.capacity) }}</td>
                <td class="numeric">
                  {{ formatResistance(row.resistance) }}
                </td>
                <td>
                  <span
                    class="grade-text"
                    :style="{ color: getGradeColor(row.grade) }"
                  >
                    {{ row.grade || '未分选' }}
                  </span>
                </td>
              </tr>

              <tr v-if="dashboardData.results.length === 0">
                <td colspan="4" class="table-empty">
                  暂无电芯分选结果
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <p class="table-note">
          明细为部分示例记录，顶部指标依据完整档位汇总计算。
        </p>
      </section>
    </div>
  </main>
</template>

<!-- 覆盖 Vite 示例项目默认的页面布局，保证看板铺满页面。 -->
<style>
html,
body {
  margin: 0;
  min-width: 320px;
  min-height: 100%;
}

body {
  display: block;
  background: #f3f6fb;
}

#app {
  width: 100%;
  max-width: none;
  margin: 0;
  padding: 0;
  text-align: left;
}
</style>

<style scoped>
.dashboard-page,
.dashboard-page * {
  box-sizing: border-box;
}

.dashboard-page {
  min-height: 100vh;
  padding: 24px;
  background: #f3f6fb;
  color: #1f2937;
  font-family:
    -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei',
    sans-serif;
  line-height: 1.5;
}

.dashboard-content {
  max-width: 1440px;
  margin: 0 auto;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 24px;
}

.page-header h1 {
  margin: 0;
  font-size: 26px;
  line-height: 1.4;
}

.page-description {
  margin: 8px 0 0;
  color: #6b7280;
  font-size: 14px;
}

.mock-badge {
  flex-shrink: 0;
  padding: 6px 12px;
  border-radius: 999px;
  background: #dbeafe;
  color: #1d4ed8;
  font-size: 12px;
  font-weight: 600;
}

.cards {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
  margin-bottom: 24px;
}

.card,
.panel {
  min-width: 0;
  padding: 20px;
  border: 1px solid #e5e7eb;
  border-radius: 12px;
  background: #fff;
  box-shadow: 0 2px 8px rgb(0 0 0 / 4%);
}

.card-label {
  margin: 0 0 8px;
  color: #6b7280;
  font-size: 14px;
  font-weight: 500;
}

.card-value {
  font-size: 34px;
  font-weight: 700;
  line-height: 1.3;
  font-variant-numeric: tabular-nums;
}

.card-unit {
  margin-left: 4px;
  color: #6b7280;
  font-size: 14px;
  font-weight: 400;
}

.card-description {
  margin: 10px 0 0;
  color: #6b7280;
  font-size: 12px;
}

.text-blue {
  color: #2563eb;
}

.text-green {
  color: #047857;
}

.text-red {
  color: #dc2626;
}

.panel {
  margin-bottom: 24px;
}

.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
  margin-bottom: 16px;
}

.panel-header h2 {
  margin: 0;
  font-size: 18px;
}

.panel-description {
  color: #6b7280;
  font-size: 13px;
}

.chart-wrapper {
  position: relative;
}

.chart {
  width: 100%;
  height: 360px;
}

.chart-empty {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: #fff;
  color: #6b7280;
  font-size: 14px;
}

.grade-summary {
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: 12px 24px;
  margin: 16px 0 0;
  padding: 16px 0 0;
  border-top: 1px solid #f3f4f6;
  list-style: none;
}

.grade-summary-item {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}

.grade-summary-item strong {
  font-variant-numeric: tabular-nums;
}

.grade-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
}

.table-wrapper {
  overflow-x: auto;
}

.table-wrapper:focus-visible {
  outline: 2px solid #2563eb;
  outline-offset: 4px;
}

table {
  width: 100%;
  min-width: 640px;
  border-collapse: collapse;
  font-size: 14px;
}

th,
td {
  padding: 14px 12px;
  border-bottom: 1px solid #e5e7eb;
  text-align: left;
  white-space: nowrap;
}

th {
  background: #f9fafb;
  color: #4b5563;
  font-weight: 600;
}

tbody tr:hover {
  background: #f8fafc;
}

.numeric {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.cell-code {
  font-family: Consolas, 'Courier New', monospace;
}

.grade-text {
  font-weight: 700;
}

.table-empty {
  padding: 40px 12px;
  color: #6b7280;
  text-align: center;
}

.table-note {
  margin: 12px 0 0;
  color: #6b7280;
  font-size: 12px;
}

@media (max-width: 768px) {
  .dashboard-page {
    padding: 16px;
  }

  .page-header {
    flex-direction: column;
  }

  .page-header h1 {
    font-size: 22px;
  }

  .cards {
    grid-template-columns: 1fr;
  }

  .card,
  .panel {
    padding: 16px;
  }

  .chart {
    height: 300px;
  }
}
</style>