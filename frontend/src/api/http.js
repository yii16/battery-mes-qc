import axios from 'axios'

export const http = axios.create({
  baseURL: 'http://127.0.0.1:8000/api',
  timeout: 30000,
  withCredentials: true,
})

// 自动解包后端返回的 {code:200, msg:'success', data:...}
http.interceptors.response.use(
  (res) => {
    const body = res.data
    if (body && body.code !== 200) {
      return Promise.reject(new Error(body.msg || '请求失败'))
    }
    return body.data
  },
  (err) => {
    const body = err.response?.data
    return Promise.reject(new Error(body?.msg || err.message))
  }
)