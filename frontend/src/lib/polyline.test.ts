import { expect, it } from 'vitest'
import { decodeLine } from './polyline'

it('reads the example Google publishes with the format, here at 3 decimals instead of 5', () => {
  // 38.5,-120.2  40.7,-120.95  43.252,-126.453 at 5 decimals
  expect(decodeLine('_p~iF~ps|U_ulLnnqC_mqNvxq`@')).toEqual([[3850, -12020], [4070, -12095], [4325.2, -12645.3]])
})

it('reads nothing as no points', () => {
  expect(decodeLine('')).toEqual([])
})
