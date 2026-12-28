# Watch and control an iPhone simulator from Flash for iOS

On the Mac running Flash and Xcode, boot the iPhone or iPad simulator
you want to inspect. Enable Remote agent access (Terminal), Let Flash
act on this computer, and Computer Use in Flash settings on that Mac.
These existing controls must remain enabled for the preview to work.

Pair your personal iPhone or iPad with that Flash computer. In Flash for
iOS, choose **Devices → Simulator previews** and select the running
simulator by its name. Flash displays periodically refreshed screenshots
of that exact simulator, not a live video stream or the Mac desktop.

Choose **Choose an app to control** only if you want to interact with a
development app installed on that simulator. Flash prepares Xcode's
existing UI-testing helper and activates your selected app without
relaunching it. Initial preparation can take several minutes. When ready,
tap or swipe the preview, or use the text field to type into the app.
If the app is no longer in the foreground or its display orientation
changed, interactions are refused rather than directed elsewhere.

Stop the preview when finished. Leaving the page, switching computers,
or backgrounding the iOS app stops it; an abandoned connection expires
after 45 seconds. Turning off remote access or Computer Use revokes it.
This does not shut down the simulator, remove apps, or touch physical
iPhones, iPads, Watches, or the Mac desktop. Only the authenticated,
personal owner-paired iOS device can use a preview ID; shared devices,
team member accounts, and other paired phones cannot reuse it.

Extension-provided app pages remain accessible in Devices using existing
authenticated Flash page links. Flash does not proxy arbitrary local
development servers or expose new host ports for this feature.
