import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs

Popup {
    id: panel
    objectName: "settingsPanel"
    popupType: Popup.Item
    required property Item visualSource
    property bool translationDisplay: false
    property int currentTab: 0
    property url guestFile: bridge.view.guestLrcUrl
    function clockText(value) {
        var s = Math.max(0, value || 0), m = Math.floor(s / 60), r = s - m * 60
        return m + ":" + (r < 10 ? "0" : "") + r.toFixed(1)
    }
    function guestLrcName() {
        var pending = guestFile.toString()
        if (!pending.length) return bridge.view.guestLrc
        if (pending === String(bridge.view.guestLrcUrl || "")) return bridge.view.guestLrc || pending.split("/").pop()
        var name = pending.split("/").pop()
        try { return decodeURIComponent(name) } catch (e) { return name }
    }
    width: Math.min(430, parent.width - 24)
    height: Math.min(740, parent.height - 88)
    x: parent.width - width - 16; y: 68
    padding: 22; modal: false; focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    enter: Transition { NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 180 } }
    exit: Transition { NumberAnimation { property: "opacity"; to: 0; duration: 120 } }
    background: Item {
        id: glass
        // Capture only the television, never this popup: no feedback loop.
        ShaderEffectSource {
            id: backdrop; sourceItem: panel.visualSource
            textureSize: Qt.size(Math.max(1,panel.visualSource.width/3),Math.max(1,panel.visualSource.height/3))
            live: panel.visible; visible: false; hideSource: false
        }
        Rectangle { x: -4; y: 6; width: parent.width+8; height: parent.height+8; radius: 26; color: "#38000000" }
        ShaderEffect {
            anchors.fill: parent
            property variant source: backdrop
            property vector4d region: {
                // Include geometry dependencies so resizing recomputes the map.
                var update = panel.x + panel.y + panel.visualSource.x + panel.visualSource.y
                var origin = glass.mapToItem(panel.visualSource, 0, 0)
                return Qt.vector4d(origin.x / panel.visualSource.width,origin.y / panel.visualSource.height,
                                   width / panel.visualSource.width,height / panel.visualSource.height)
            }
            property vector2d panelSize: Qt.vector2d(width,height)
            property vector2d backdropSize: Qt.vector2d(panel.visualSource.width,panel.visualSource.height)
            fragmentShader: "shaders/glass.qsb"
        }
    }
    contentItem: Column {
        spacing: 14
        Row {
            width: parent.width
            Column {
                width: parent.width - 44; spacing: 4
                Label { text: "Ajustes"; color: "white"; font.pixelSize: 23; font.weight: Font.DemiBold }
                Label { text: "Dale tu estilo a la fiesta"; color: "#b9c6dc"; font.pixelSize: 12 }
            }
            GlassButton { text: "✕"; Accessible.name: "Cerrar ajustes"; onClicked: panel.close() }
        }
        Row {
            id: tabs; width: parent.width; spacing: 5
            Repeater {
                model: ["Letra", "Ritmo", "CRT", "Guardar", "Evento", "Equipo"]
                GlassButton {
                    required property string modelData
                    required property int index
                    width: (tabs.width - 25)/6; text: modelData; font.pixelSize: 11; leftPadding: 5; rightPadding: 5
                    onClicked: panel.currentTab = index
                    background: Rectangle {
                        radius: 10; color: panel.currentTab === index ? "#387cdcc0" : "#16ffffff"
                        border.width: 1; border.color: panel.currentTab === index ? "#809ce9d1" : "#20ffffff"
                    }
                }
            }
        }
        Rectangle { width: parent.width; height: 1; color: "#22e4eaff" }
        ScrollView {
            id: scroller
            width: parent.width; height: panel.availableHeight - y - footer.height - 12
            clip: true; contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            Loader {
                width: scroller.availableWidth - 8
                sourceComponent: [lyricsPage, rhythmPage, crtPage, accountPage, eventPage, setupPage][panel.currentTab]
            }
        }
        Label { id: footer; text: "Los cambios se guardan automáticamente"; color: "#93a7bd"; font.pixelSize: 11 }
    }
    component Heading: Label {
        width: parent.width; color: "#a0ebd3"; font.pixelSize: 11; font.bold: true
        font.letterSpacing: 1.2; topPadding: 10
    }
    component Hint: Label { width: parent.width; wrapMode: Text.Wrap; color: "#bac5d8"; font.pixelSize: 12 }
    component Input: TextField {
        width: parent.width; height: 40; selectByMouse: true
        color: "white"; placeholderTextColor: "#aebdd2"; leftPadding: 12
        background: Rectangle { radius: 10; color: "#30000000"; border.color: "#40ffffff" }
    }
    component Toggle: Switch {
        id: toggle; width: parent.width; font.pixelSize: 13; hoverEnabled: true
        indicator: Rectangle {
            x: toggle.width - width; y: (toggle.height-height)/2; width: 38; height: 22; radius: 11
            color: toggle.checked ? "#64d7b2" : "#40526378"; border.color: "#44e7f2ff"
            Rectangle { x: toggle.checked ? 18 : 3; y: 3; width: 16; height: 16; radius: 8; color: "white" }
        }
        contentItem: Text { text: toggle.text; color: "#e5ebf5"; font: toggle.font; verticalAlignment: Text.AlignVCenter; rightPadding: 48 }
    }
    Component {
        id: lyricsPage
        Column {
            spacing: 15
            SettingChoice { label: "Tema completo"; settingKey: "theme"; labels: ["Clásico", "Vaporwave", "Matrix", "Super Nintendo"]; values: ["classic","vaporwave","matrix","snes"] }
            Heading { text: "LETRA PRINCIPAL" }
            SettingSlider { label: "Tamaño"; settingKey: "fontSize"; minimum: 3; maximum: 16; increment: .5 }
            SettingChoice { label: "Tipografía"; settingKey: "font"; labels: ["Arcade", "Space Grotesk", "Impact", "Courier", "Georgia", "Sistema"]; values: ["arcade","grotesk","impact","courier","georgia","system"] }
            SettingSlider { label: "Palabras por frase"; settingKey: "phrase"; minimum: 1; maximum: 4; increment: 1 }
            SettingSlider { label: "Espacio entre palabras"; settingKey: "wordSpacing"; minimum: 0; maximum: 3; increment: .1 }
            Toggle { text: "MAYÚSCULAS"; checked: bridge.settings.upper; onToggled: bridge.setSetting("upper",checked) }
            Heading { text: "LEGIBILIDAD" }
            SettingSlider { label: "Grosor del borde"; settingKey: "stroke"; minimum: 0; maximum: 6; increment: 1 }
            SettingSlider { label: "Sombra"; settingKey: "shadow" }
            Toggle { text: "Contraste por zonas"; checked: bridge.settings.smartContrast; onToggled: bridge.setSetting("smartContrast",checked) }
            Toggle { text: "Easter eggs"; checked: bridge.settings.easterEggs; onToggled: bridge.setSetting("easterEggs",checked) }
            Heading { text: "SEGUNDA PANTALLA" }
            Hint { text: "La letra original aquí, la traducción en otra ventana." }
            SettingChoice { label: "Idioma original"; settingKey: "fromLang"; labels: ["Español","English","Français","Português","Italiano","Deutsch"]; values: ["es","en","fr","pt","it","de"] }
            SettingChoice { label: "Traducción"; settingKey: "toLang"; labels: ["Español","English","Français","Português","Italiano","Deutsch"]; values: ["es","en","fr","pt","it","de"] }
            Hint { text: bridge.view.translationEngine }
            GlassButton { width: parent.width; text: "Abrir segunda pantalla"; visible: !panel.translationDisplay; onClicked: bridge.openTranslation() }
            Hint { text: "Traducción por frase con MyMemory. Requiere conexión y está sujeta a cuota." }
        }
    }
    Component {
        id: rhythmPage
        Column {
            spacing: 15
            Heading { text: "FLASHES" }
            SettingChoice { label: "Paleta"; settingKey: "palette"; labels: ["RGB intenso","Pastel","Neón","Atardecer","Océano","Blanco y negro"]; values: ["rgb","pastel","neon","sunset","ocean","byn"] }
            SettingChoice { label: "Modo visual"; settingKey: "mood"; labels: ["Automático", "Fiesta", "Fluido"]; values: ["auto","party","chill"] }
            SettingSlider { label: "Fuerza del flash"; settingKey: "strength" }
            Toggle { text: "Pulso de color"; checked: bridge.settings.pulseColor; onToggled: bridge.setSetting("pulseColor",checked) }
            Toggle { text: "Flash blanco"; checked: bridge.settings.pulseWhite; onToggled: bridge.setSetting("pulseWhite",checked) }
            SettingSlider { label: "Umbral base · más bajo = más sensible"; settingKey: "threshold"; minimum: 1.5; maximum: 10; increment: .25 }
            Toggle { text: "Adaptar al ruido de la canción"; checked: bridge.settings.autoThreshold; onToggled: bridge.setSetting("autoThreshold",checked) }
            Hint { text: bridge.view.thresholdStatus }
            Heading { text: "ECUALIZADOR DE DETECCIÓN" }
            SettingSlider { label: "Graves · 35–220 Hz (%)"; settingKey: "bassGain"; maximum: 200; increment: 5 }
            SettingSlider { label: "Agudos · 2,5–10 kHz (%)"; settingKey: "trebleGain"; maximum: 200; increment: 5 }
            Hint { text: "Medios excluidos. 100% = normal; 0% desactiva la banda. Solo afecta a la detección de percusión del sistema, no al sonido ni al mapa de beats." }
            Heading { text: "SINCRONIZACIÓN" }
            SettingChoice { label: "Fuente del ritmo"; settingKey: "source"; labels: ["Percusión del sistema", "Mapa / calibración"]; values: ["loopback","grid"] }
            Hint { text: bridge.view.audio }
            SettingChoice { label: "Disparar con"; settingKey: "timing"; labels: bridge.settings.source === "loopback" ? ["Golpes", "Acentos fuertes", "Posibles drops"] : ["Beats", "Compases", "Secciones"]; values: ["beats","bars","sections"] }
            SettingChoice { label: "Perfil de esta canción"; settingKey: "genre"; current: bridge.view.genreKey; labels: ["Automático", "Salsa", "Bachata", "Reguetón", "Merengue", "Cumbia", "Electrónica", "Pop", "Rock", "Mixto"]; values: ["auto","salsa","bachata","reggaeton","merengue","cumbia","electronic","pop","rock","mixed"] }
            Hint { text: bridge.view.genreOrigin }
            Heading { text: "AJUSTE FINO" }
            SettingSlider { label: "Desfase (ms)"; settingKey: "offset"; minimum: -500; maximum: 500; increment: 10; current: bridge.view.offset }
            Hint { text: "Negativo retrasa el flash. El audio en directo no puede anticipar un golpe." }
            Row { spacing: 8; GlassButton { text: "Marcar beat"; onClicked: bridge.tapBeat() } GlassButton { text: "Restablecer"; onClicked: bridge.resetRhythm() } }
            Hint { text: bridge.view.message; visible: text.length > 0 }
            Heading { text: "FONDO Y EFECTOS" }
            Toggle { text: "Detectar baladas automáticamente"; checked: bridge.settings.autoMood; onToggled: bridge.setSetting("autoMood",checked) }
            SettingChoice { label: "Fondo fluido"; settingKey: "fluidStyle"; labels: ["Ondas", "Espiral", "Plasma", "Aurora"]; values: [0,1,2,3] }
            Toggle { text: "Estelas"; checked: bridge.settings.trails; onToggled: bridge.setSetting("trails",checked) }
            Toggle { text: "Espectro de ritmo"; checked: bridge.settings.spectrum; onToggled: bridge.setSetting("spectrum",checked) }
            Toggle { text: "Rebote de la letra"; checked: bridge.settings.beatBounce; onToggled: bridge.setSetting("beatBounce",checked) }
            Toggle { text: "Partículas en drops"; checked: bridge.settings.dropFx; onToggled: bridge.setSetting("dropFx",checked) }
            GlassButton { text: "Probar partículas"; onClicked: bridge.testDrop() }
            Toggle { text: "QR de la canción · Q"; checked: bridge.settings.qrEnabled; onToggled: bridge.setSetting("qrEnabled",checked) }
            Hint { text: "El QR abre la canción en Spotify. Las barras representan el ritmo detectado." }
            Heading { text: "TRANSICIÓN DE CANCIÓN" }
            SettingChoice { label: "Efecto"; settingKey: "transition"; labels: ["TV antigua", "Obturador", "Vinilo", "Flash de color", "Ninguna"]; values: ["tv","shutter","vinyl","flashcolor","none"] }
            GlassButton { width: parent.width; text: "Probar transición"; onClicked: bridge.testTransition() }
        }
    }
    Component {
        id: crtPage
        Column {
            spacing: 15
            Heading { text: "CRISTAL" }
            GlassButton { text: "CRT · todo / nada"; onClicked: bridge.toggleCrt() }
            Toggle { text: "Mueble de TV"; checked: bridge.settings.tv; onToggled: bridge.setSetting("tv", checked) }
            Toggle { text: "Ojo de pez"; checked: bridge.settings.fish; onToggled: bridge.setSetting("fish",checked) }
            Toggle { text: "Scanlines"; checked: bridge.settings.scanOn; onToggled: bridge.setSetting("scanOn",checked) }
            Toggle { text: "Parpadeo CRT"; checked: bridge.settings.flicker; onToggled: bridge.setSetting("flicker",checked) }
            Toggle { text: "Inclinación"; checked: bridge.settings.tilt; onToggled: bridge.setSetting("tilt",checked) }
            Toggle { text: "Banda de refresco"; checked: bridge.settings.refresh; onToggled: bridge.setSetting("refresh",checked) }
            SettingSlider { label: "Curvatura"; settingKey: "lens" }
            SettingSlider { label: "Líneas CRT"; settingKey: "scan" }
            SettingSlider { label: "Máscara RGB"; settingKey: "mask" }
            SettingSlider { label: "Viñeta"; settingKey: "vignette" }
            SettingSlider { label: "Grano"; settingKey: "grain" }
            Heading { text: "RENDIMIENTO" }
            Toggle { text: "Calidad automática"; checked: bridge.settings.autoQuality; onToggled: bridge.setSetting("autoQuality",checked) }
            Hint { text: bridge.view.performance }
            SettingSlider { label: "Resolución de efectos"; settingKey: "quality"; minimum: .5; maximum: 1; increment: .1 }
            Toggle { text: "Movimiento reducido"; checked: bridge.settings.reducedMotion; onToggled: bridge.setSetting("reducedMotion", checked) }
        }
    }
    Component {
        id: accountPage
        Column {
            spacing: 15
            Heading { text: "ESTILOS POR GÉNERO" }
            Hint { text: "Elige un aspecto. La sensibilidad y la sincronización se conservan. Puedes guardarlo para una canción, artista o álbum más abajo." }
            Repeater {
                model: bridge.genreStyles
                Rectangle {
                    required property var modelData
                    width: parent.width; height: recipeContent.height+24; radius: 14
                    color: modelData.active ? "#224bd9ae" : "#12ffffff"
                    border.color: modelData.active ? "#809ce9d1" : "#28ffffff"
                    Column {
                        id: recipeContent; x: 12; y: 12; width: parent.width-24; spacing: 8
                        Label { width: parent.width; text: modelData.name; color: "white"; font.pixelSize: 16; font.bold: true }
                        Hint { text: modelData.description }
                        Row {
                            spacing: 6
                            Repeater { model: modelData.colors; Rectangle { required property string modelData; width: 22; height: 8; radius: 4; color: modelData } }
                        }
                        GlassButton { text: modelData.active ? "Aplicado" : "Aplicar estilo"; enabled: !modelData.active; onClicked: bridge.applyGenreStyle(modelData.key) }
                    }
                }
            }
            Heading { text: "PRESETS POR MÚSICA" }
            Toggle { text: "Bloquear configuración global"; checked: bridge.settings.globalLock; onToggled: bridge.setSetting("globalLock",checked) }
            Hint { text: bridge.view.preset ? "Activo: " + bridge.view.preset : "Guarda este aspecto para una canción, artista o álbum." }
            Row {
                spacing: 6
                GlassButton { text: "Canción"; onClicked: bridge.savePreset("song") }
                GlassButton { text: "Artista"; onClicked: bridge.savePreset("artist") }
                GlassButton { text: "Álbum"; onClicked: bridge.savePreset("album") }
            }
            Repeater {
                model: bridge.presets
                Row {
                    required property var modelData
                    width: parent.width; spacing: 6
                    Label { width: parent.width-46; anchors.verticalCenter: parent.verticalCenter; text: (modelData.active ? "● " : "")+modelData.label; elide: Text.ElideMiddle; color: "#dce5f3"; font.pixelSize: 12 }
                    GlassButton { text: "×"; Accessible.name: "Borrar " + modelData.label; onClicked: bridge.deletePreset(modelData.key) }
                }
            }
            GlassButton { text: "Ver / importar presets"; onClicked: presetEditor.visible=!presetEditor.visible }
            Column {
                id: presetEditor; width: parent.width; spacing: 8; visible: false
                TextArea { id: presetJson; width: parent.width; height: 130; text: bridge.presetSummary; wrapMode: TextEdit.WrapAnywhere; selectByMouse: true; color: "white"; font.pixelSize: 11; background: Rectangle { radius: 8; color: "#50000000" } }
                Row { spacing: 8; GlassButton { text: "Copiar"; onClicked: bridge.copyPresets() } GlassButton { text: "Importar JSON"; onClicked: bridge.importPresets(presetJson.text) } }
            }
            GlassButton { text: "Borrar todos los presets"; onClicked: panel.confirmAction("presets", "¿Borrar todos los presets guardados?") }
            Heading { text: "PALETA DEL FLUIDO" }
            Toggle { text: "Paleta manual · ignora portada"; checked: bridge.settings.customPal; onToggled: bridge.setSetting("customPal",checked) }
            Hint { text: "Toca una muestra para elegir el color en la paleta, o escribe su código." }
            Repeater {
                model: 5
                Row {
                    required property int index
                    width: parent.width; spacing: 10
                    Button {
                        width: 36; height: 36; padding: 0
                        Accessible.name: "Elegir color " + (index + 1)
                        onClicked: colorPicker.openFor(index, bridge.settings.customPalCols[index])
                        background: Rectangle {
                            radius: 9; color: bridge.settings.customPalCols[index]
                            border.width: 1; border.color: parent.hovered ? "#a0ebd3" : "#60ffffff"
                        }
                    }
                    TextField {
                        width: parent.width-46; height: 36; maximumLength: 7; selectByMouse: true; color: "white"
                        text: bridge.settings.customPalCols[index]
                        onEditingFinished: {
                            bridge.setPaletteColor(index, text)
                            // Keep the field following the saved palette, also after a pick with the mouse.
                            text = Qt.binding(function() { return bridge.settings.customPalCols[index] })
                        }
                        background: Rectangle { radius: 8; color: "#30000000"; border.color: "#40ffffff" }
                    }
                }
            }
            GlassButton { text: "Colores aleatorios"; onClicked: bridge.randomPalette() }
            Heading { text: "COPIA DE CONFIGURACIÓN" }
            Hint { text: "Incluye ajustes, presets y calibraciones. La importación sustituye los de este equipo." }
            GlassButton { width: parent.width; text: "Exportar configuración"; onClicked: saveConfig.open() }
            GlassButton { width: parent.width; text: "Importar configuración"; onClicked: loadConfig.open() }
            Hint { text: bridge.view.message; visible: text.length > 0 }
            GlassButton { width: parent.width; text: "Restablecer configuración"; onClicked: panel.confirmAction("reset", "¿Restablecer los ajustes? Se conservarán tus presets.") }
        }
    }
    Component {
        id: setupPage
        Column {
            id: setupContent
            property bool ownApp: false
            spacing: 10
            Heading { text: "CONECTAR SPOTIFY" }
            Hint { text: bridge.view.status }
            Hint { visible: bridge.view.credentialsImported; text: "FIESTA encontró e importó una sesión anterior." }
            GlassButton {
                width: parent.width
                text: bridge.view.loggedIn ? "Reconectar Spotify" : "Conectar con Spotify"
                onClicked: bridge.connectSpotify("")
            }
            Hint { text: "Se abre Spotify en el navegador. Acepta el acceso y FIESTA se conecta solo." }
            Hint { visible: bridge.view.clientConfigured; text: "Se usará tu app de Spotify guardada. Puedes cambiarla abajo." }
            GlassButton { width: parent.width; text: "Desconectar Spotify"; visible: bridge.view.loggedIn; onClicked: bridge.disconnectSpotify() }
            Hint { text: bridge.view.message; visible: text.length > 0 }
            GlassButton {
                text: setupContent.ownApp ? "Ocultar app propia" : "Usar mi propia app de Spotify"
                onClicked: setupContent.ownApp = !setupContent.ownApp
            }
            Column {
                visible: setupContent.ownApp
                width: parent.width
                spacing: 10
                Hint { text: "Opcional. Necesaria si tu cuenta no está autorizada en la app de FIESTA o si prefieres tu propia app." }
                Hint { text: "1. Crea una app en Spotify Developer." }
                GlassButton { width: parent.width; text: "Abrir Spotify Developer"; onClicked: bridge.spotifyDashboard() }
                Hint { text: "2. Añade http://127.0.0.1:8888/callback como Redirect URI." }
                GlassButton { width: parent.width; text: "Copiar dirección de redirección"; onClicked: bridge.copySpotifyCallback() }
                Hint { text: "3. Pega el Client ID (32 caracteres) y autoriza." }
                Input {
                    id: clientId; placeholderText: "Client ID de tu app"; Accessible.name: placeholderText
                    maximumLength: 80
                }
                Hint {
                    visible: clientId.text.trim().length > 0 && !/^[a-fA-F0-9]{32}$/.test(clientId.text.trim())
                    text: "El Client ID tiene 32 caracteres hexadecimales."
                }
                GlassButton {
                    width: parent.width; text: "Autorizar con mi app"
                    enabled: /^[a-fA-F0-9]{32}$/.test(clientId.text.trim())
                    onClicked: bridge.connectSpotify(clientId.text)
                }
                GlassButton {
                    width: parent.width; text: "Volver a la app de FIESTA"
                    visible: bridge.view.clientConfigured
                    onClicked: bridge.resetSpotifyClient()
                }
            }
            Heading { text: "FIESTA NATIVE · " + bridge.view.version }
            GlassButton { width: parent.width; text: "Buscar actualización"; onClicked: bridge.checkUpdate() }
            Hint {
                visible: text.length > 0
                text: bridge.view.updateVersion ? "Disponible la versión " + bridge.view.updateVersion : bridge.view.updateStatus
            }
            GlassButton { width: parent.width; text: "Ver cambios"; visible: bridge.view.updatePage.length > 0; onClicked: bridge.openUpdate(false) }
            GlassButton { width: parent.width; text: "Descargar actualización"; visible: bridge.view.updateDownload.length > 0; onClicked: bridge.openUpdate(true) }
        }
    }
    Component {
        id: eventPage
        Column {
            spacing: 10
            Heading { text: "MODO INVITADO" }
            Hint { text: "Reproduce tu música en este equipo. Pulsa Empezar al iniciar la canción o carga un LRC para seguir la letra." }
            Input { id: guestTitle; placeholderText: "Título (opcional)"; Accessible.name: placeholderText; maximumLength: 96
                Component.onCompleted: text = bridge.settings.guestTitle || "" }
            Input { id: guestArtist; placeholderText: "Artista (opcional)"; Accessible.name: placeholderText; maximumLength: 96
                Component.onCompleted: text = bridge.settings.guestArtist || "" }
            Row {
                spacing: 8
                GlassButton { text: "Elegir LRC"; onClicked: chooseLrc.open() }
                GlassButton { text: "Quitar LRC"; visible: panel.guestFile.toString().length > 0 || bridge.view.guestLrc.length > 0
                    onClicked: { panel.guestFile = ""; bridge.clearGuestLrc() } }
            }
            Hint {
                visible: panel.guestFile.toString().length > 0 || bridge.view.guestLrc.length > 0
                text: "LRC: " + panel.guestLrcName()
            }
            GlassButton { width: parent.width; text: bridge.view.guest ? "Aplicar pista invitada" : "Activar modo invitado"
                onClicked: {
                    var pending = panel.guestFile.toString(), loaded = String(bridge.view.guestLrcUrl || "")
                    var newFile = pending.length > 0 && pending !== loaded
                    var unchanged = guestTitle.text === (bridge.settings.guestTitle || "")
                    if (bridge.startGuest(unchanged && newFile ? "" : guestTitle.text, guestArtist.text, panel.guestFile)) {
                        guestTitle.text = bridge.settings.guestTitle || ""
                        guestArtist.text = bridge.settings.guestArtist || ""
                    }
                } }
            Row {
                visible: bridge.view.guest; spacing: 8
                GlassButton { text: bridge.view.playing ? "Pausar" : "Empezar / continuar"
                    onClicked: bridge.syncGuest(!bridge.view.playing, bridge.position) }
                GlassButton { text: "Volver a Spotify"; onClicked: bridge.returnSpotify() }
            }
            Hint { visible: bridge.view.guest && bridge.view.guestLrc.length > 0
                text: "Si la letra va temprano, pulsa -0.5 s; si va tarde, +0.5 s. 0:00 vuelve al inicio." }
            Row {
                visible: bridge.view.guest; spacing: 8
                Label { width: 58; height: 38; text: panel.clockText(bridge.position); color: "white"; font.pixelSize: 14; font.bold: true; verticalAlignment: Text.AlignVCenter }
                GlassButton { text: "-0.5 s"; Accessible.name: "Atrasar la letra medio segundo"
                    onClicked: bridge.syncGuest(bridge.view.playing, Math.max(0, bridge.position - .5)) }
                GlassButton { text: "+0.5 s"; Accessible.name: "Adelantar la letra medio segundo"
                    onClicked: bridge.syncGuest(bridge.view.playing, bridge.position + .5) }
                GlassButton { text: "0:00"; Accessible.name: "Volver al inicio de la letra"
                    onClicked: bridge.syncGuest(bridge.view.playing, 0) }
            }
            Row {
                visible: bridge.view.guest && bridge.view.guestLrc.length > 0; width: parent.width; spacing: 8
                Input { id: seekSeconds; width: parent.width - seekButton.width - 8; placeholderText: "Ir a un segundo exacto"; Accessible.name: placeholderText
                    validator: DoubleValidator { bottom: 0; top: 86400; decimals: 2; notation: DoubleValidator.StandardNotation; locale: "C" } }
                GlassButton { id: seekButton; text: "Sincronizar"; enabled: seekSeconds.acceptableInput
                    onClicked: bridge.syncGuest(true, Number(seekSeconds.text)) }
            }
            Heading { text: "PERRE’UTT LAB" }
            Hint { text: "Peticiones desde móviles en la misma red Wi-Fi. Si el firewall pregunta, permite redes privadas." }
            GlassButton { width: parent.width; text: bridge.view.labUrl ? "Cerrar LAB" : "Abrir peticiones"; onClicked: bridge.setLab(!bridge.view.labUrl) }
            Hint { visible: bridge.view.labUrl.length > 0; text: bridge.view.labUrl + "  ·  " + bridge.view.labQueue.length + " pendientes" }
            GlassButton { width: parent.width; visible: bridge.view.labUrl.length > 0; text: "Abrir mesa del anfitrión"; onClicked: bridge.openLabDesk() }
            GlassButton { width: parent.width; visible: bridge.view.labUrl.length > 0; text: "Copiar PIN de la mesa"; onClicked: bridge.copyLabPin() }
            Toggle { visible: bridge.view.labUrl.length > 0; text: "Mostrar QR de peticiones"; checked: bridge.settings.labQrEnabled; onToggled: bridge.setSetting("labQrEnabled", checked) }
            Toggle { visible: bridge.view.labUrl.length > 0; text: "Mostrar LAB en la segunda pantalla"; checked: bridge.settings.labSecond; onToggled: bridge.setSetting("labSecond", checked) }
            Heading { text: "MODO EVENTO" }
            Toggle { text: "Pantalla completa y sin suspensión"; checked: bridge.settings.eventMode; onToggled: bridge.setSetting("eventMode",checked) }
            SettingChoice { label: "Pantalla de FIESTA"; settingKey: "eventScreen"
                labels: bridge.view.screens.map(screen => screen.label); values: bridge.view.screens.map(screen => screen.id) }
            Toggle { text: "Reiniciar FIESTA si se cierra con error"; checked: bridge.settings.eventWatchdog; onToggled: bridge.setSetting("eventWatchdog",checked) }
            Hint { text: "La recuperación se activa la próxima vez que abras FIESTA con modo evento." }
            Toggle { visible: bridge.view.windowsHost; text: "Abrir FIESTA al iniciar Windows"; checked: bridge.view.autostart; onToggled: bridge.setAutostart(checked) }
            GlassButton { width: parent.width; visible: bridge.view.windowsHost; text: "Abrir ajustes de notificaciones"; onClicked: bridge.openFocusSettings() }
            Hint { text: bridge.view.eventStatus; visible: text.length > 0 }
            Hint { text: bridge.view.message; visible: text.length > 0 }
        }
    }
    FileDialog {
        id: chooseLrc
        title: "Elegir letra sincronizada"
        nameFilters: ["Letras sincronizadas (*.lrc)", "Todos los archivos (*)"]
        onAccepted: panel.guestFile = selectedFile
    }
    FileDialog {
        id: saveConfig
        title: "Exportar configuración de FIESTA"
        fileMode: FileDialog.SaveFile
        defaultSuffix: "json"
        nameFilters: ["Configuración (*.json)"]
        onAccepted: bridge.exportSettings(selectedFile)
    }
    FileDialog {
        id: loadConfig
        title: "Importar configuración de FIESTA"
        nameFilters: ["Configuración (*.json)"]
        onAccepted: bridge.importSettings(selectedFile)
    }
    ColorPicker {
        id: colorPicker
        parent: panel.contentItem
        anchors.centerIn: parent
        onPicked: bridge.setPaletteColor(colorPicker.index, color)
    }
    onClosed: colorPicker.close()
    function confirmAction(action, message) { confirmation.action=action; confirmation.message=message; confirmation.open() }
    Popup {
        id: confirmation
        property string action
        property string message
        parent: panel.contentItem; anchors.centerIn: parent; width: parent.width; padding: 18; modal: true
        background: Rectangle { radius: 16; color: "#f0212c3b"; border.color: "#6089e6c8" }
        contentItem: Column {
            spacing: 16
            Label { width: parent.width; text: confirmation.message; wrapMode: Text.Wrap; color: "white" }
            Row { spacing: 10; GlassButton { text: "Cancelar"; onClicked: confirmation.close() } GlassButton { text: "Confirmar"; onClicked: { if (confirmation.action === "presets") bridge.clearPresets(); else bridge.resetSettings(); confirmation.close() } } }
        }
    }
}
