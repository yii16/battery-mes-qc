<script setup>
import { ref, onMounted, nextTick } from 'vue'
import * as echarts from 'echarts'

// 1. 准备模拟数据（就是我们在数据库里查出来的样子）
const data = ref({
  totalOutput: 12450,
  passRate: 72.8,
  defectRate: 1.2,
  grades: [
    { name: "A级", value: 9060 },
    { name: "B级", value: 2800 },
    { name: "C级", value: 450 },
    { name: "废品", value: 140 }
  ],
  results: [
    { cellCode: "FC-BATCH001-0001", capacity: 3050.2, resistance: 0.0121, grade: "A级" },
    { cellCode: "FC-BATCH001-0002", capacity: 2850.1, resistance: 0.0185, grade: "B级" },
    { cellCode: "FC-BATCH001-0003", capacity: 2600.5, resistance: 0.0260, grade: "C级" },
    { cellCode: "FC-BATCH001-0004", capacity: 3080.7, resistance: 0.0118, grade: "A级" },
    { cellCode: "FC-BATCH001-0005", capacity: 2750.3, resistance: 0.0192, grade: "B级" }
  ]
})

const chartRef = ref(null)
let chart = null

// 2. 页面加载后，画出 ECharts 饼图
onMounted(async () => {
  await nextTick()
  chart = echarts.init(chartRef.value)
  chart.setOption({
    tooltip: { trigger: 'item' },
    legend: { bottom: 0 },
    series: [
      {
        name: '档位分布',
        type: 'pie',
        radius: '60%',
        data: data.value.grades,
        itemStyle: {
          // A级绿，B级蓝，C级黄，废品红
          color: function(params) {
            const colors = ['#10b981', '#3b82f6', '#f59e0b', '#ef4444'];
            return colors[params.dataIndex % colors.length];
          }
        }
      }
    ]
  })
})
</script>

<template>
  <div class="page">
    <h1 style="color: #1f2937; margin-bottom: 20px;">新能源动力电池分选质检看板</h1>

    <!-- 顶部三个数据卡片 -->
    <div class="cards">
      <div class="card">
        <div class="label">今日总产能 (个)</div>
        <strong style="color: #3b82f6;">{{ data.totalOutput }}</strong>
      </div>
      <div class="card">
        <div class="label">A级合格率</div>
        <strong style="color: #10b981;">{{ data.passRate }}%</strong>
      </div>
      <div class="card">
        <div class="label">不良率</div>
        <strong style="color: #ef4444;">{{ data.defectRate }}%</strong>
      </div>
    </div>

    <!-- 图表区域 -->
    <div class="panel">
      <h2>档位分布</h2>
      <div ref="chartRef" class="chart"></div>
    </div>

    <!-- 表格区域 -->
    <div class="panel">
      <h2>电芯分选结果明细</h2>
      <table>
        <thead>
          <tr>
            <th>电芯条码</th>
            <th>放电容量(mAh)</th>
            <th>内阻(mΩ)</th>
            <th>分选结果</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in data.results" :key="row.cellCode">
            <td>{{ row.cellCode }}</td>
            <td>{{ row.capacity }}</td>
            <td>{{ row.resistance }}</td>
            <td>
              <span :style="{ color: row.grade === 'A级' ? '#10b981' : row.grade === 'B级' ? '#3b82f6' : '#ef4444', fontWeight: 'bold' }">
                {{ row.grade }}
              </span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
.page {
  min-height: 100vh;
  padding: 24px;
  background: #f3f6fb;
}
.cards {
  display: flex;
  gap: 16px;
  margin-bottom: 24px;
}
.card {
  min-width: 200px;
  padding: 20px;
  background: #fff;
  border-radius: 10px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.06);
}
.label {
  margin-bottom: 8px;
  color: #6b7280;
  font-size: 14px;
}
.card strong {
  font-size: 32px;
}
.panel {
  margin-bottom: 24px;
  padding: 20px;
  background: #fff;
  border-radius: 10px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.06);
}
.chart {
  width: 100%;
  height: 360px;
}
table {
  width: 100%;
  border-collapse: collapse;
}
th, td {
  padding: 12px;
  border-bottom: 1px solid #e5e7eb;
  text-align: left;
}
th {
  background: #f9fafb;
  color: #4b5563;
  font-weight: 600;
}
</style>