import { useEffect, useRef, useState } from 'react'

/** The search box types at full speed; the address follows once typing pauses. */
export function useQueryText(fromAddress: string, write: (q: string) => void) {
  const [q, setQ] = useState(fromAddress)
  const inAddress = useRef(fromAddress)

  // Back, forward or a link changed the address.
  useEffect(() => {
    if (fromAddress !== inAddress.current) {
      inAddress.current = fromAddress
      setQ(fromAddress)
    }
  }, [fromAddress])

  useEffect(() => {
    if (q === inAddress.current) return
    const t = setTimeout(() => {
      inAddress.current = q
      write(q)
    }, 300)
    return () => clearTimeout(t)
  }, [q, write])

  return [q, setQ] as const
}
