import { act, renderHook } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import { ApiFailure, chatApi } from '../api/chatApi'
import { useConversation } from './useConversation'

afterEach(() => vi.restoreAllMocks())

test('a stale revision (server restarted) starts a fresh conversation and retries on it', async () => {
  const send = vi.spyOn(chatApi, 'sendMessage')
    .mockRejectedValueOnce(new ApiFailure('La conversation a changé.', false, 'STALE_REVISION'))
    .mockRejectedValueOnce(new ApiFailure('autre erreur', false))
  const { result } = renderHook(() => useConversation())
  const first = result.current.id
  await act(async () => { await result.current.send('Une salade') })
  expect(result.current.id).not.toBe(first)
  expect(result.current.failure?.message).toMatch(/nouvelle conversation/)
  await act(async () => { result.current.failure!.retry() })
  await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(2))
  expect(send.mock.calls[0][0].conversation_id).toBe(first)
  expect(send.mock.calls[1][0]).toMatchObject({ conversation_id: result.current.id, expected_revision: 0, message: 'Une salade' })
})
