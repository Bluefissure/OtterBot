self.addEventListener('notificationclick', event => {
  event.notification.close()
  event.waitUntil((async () => {
    const tabs = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
    const path = event.notification.data?.kind === 'fate' ? '/fate/' : '/hunt/'
    const clock = tabs.find(tab => new URL(tab.url).pathname === path)
    return clock ? clock.focus() : self.clients.openWindow(path)
  })())
})
