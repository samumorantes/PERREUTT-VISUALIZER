import QtQuick
import QtQuick.Controls

// Picks a fluid colour: preset swatches, saturation/value square, hue bar, or hex.
Popup {
    id: picker
    objectName: "colorPicker"
    property int index: 0
    property string value: "#ffffff"
    property real hue: 0
    property real saturation: 0
    property real brightness: 1
    signal picked(string color)

    readonly property var swatches: [
        "#ff1744", "#ff7043", "#ffb300", "#ffd54f", "#aeea00", "#4caf50",
        "#00bfa5", "#00d5ff", "#2979ff", "#5b4bff", "#8e24aa", "#ff4081",
        "#ffffff", "#c9d2e3", "#7a8699", "#39404f", "#1b1f29", "#000000",
        "#5a2a91", "#8f3f7d", "#2a6b91", "#c46a3f", "#3f915a"
    ]

    function channel(v) {
        var n = Math.round(Math.max(0, Math.min(1, v)) * 255).toString(16)
        return n.length < 2 ? "0" + n : n
    }
    function toHex(c) { return "#" + channel(c.r) + channel(c.g) + channel(c.b) }
    function sync() { value = toHex(Qt.hsva(hue, saturation, brightness, 1)) }
    function choose(text) {
        if (!/^#[0-9a-fA-F]{6}$/.test(text)) return false
        var c = Qt.color(text), mx = Math.max(c.r, c.g, c.b), mn = Math.min(c.r, c.g, c.b), d = mx - mn
        hue = d === 0 ? hue : (mx === c.r ? ((c.g - c.b) / d + 6) % 6 : mx === c.g ? (c.b - c.r) / d + 2 : (c.r - c.g) / d + 4) / 6
        saturation = mx > 0 ? d / mx : 0
        brightness = mx
        value = text.toLowerCase()
        return true
    }
    function openFor(target, text) {
        index = target
        if (!choose(text)) choose("#ffffff")
        open()
    }

    width: 320
    modal: true
    focus: true
    padding: 18
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    onValueChanged: if (hexField.text !== value) hexField.text = value
    background: Rectangle { radius: 16; color: "#f0212c3b"; border.width: 1; border.color: "#6089e6c8" }
    contentItem: Column {
        spacing: 12
        Label {
            width: parent.width; text: "Color " + (picker.index + 1) + " de 5"
            color: "white"; font.pixelSize: 16; font.bold: true; elide: Text.ElideRight
        }
        Item {
            id: field
            width: parent.width; height: 150
            Rectangle { anchors.fill: parent; color: Qt.hsva(picker.hue, 1, 1, 1); border.width: 1; border.color: "#40ffffff" }
            Rectangle {
                width: field.width; height: field.height
                gradient: Gradient { orientation: Gradient.Horizontal
                    GradientStop { position: 0; color: "#ffffffff" }
                    GradientStop { position: 1; color: "#00ffffff" }
                }
            }
            Rectangle {
                width: field.width; height: field.height
                gradient: Gradient {
                    GradientStop { position: 0; color: "#00000000" }
                    GradientStop { position: 1; color: "#ff000000" }
                }
            }
            Rectangle {
                x: picker.saturation * (field.width - 18); y: (1 - picker.brightness) * (field.height - 18)
                width: 18; height: 18; radius: 9; color: picker.value
                border.width: 2; border.color: "white"
            }
            MouseArea {
                anchors.fill: parent; cursorShape: Qt.CrossCursor
                function pickAt(x, y) {
                    picker.saturation = Math.max(0, Math.min(1, x / (width - 18)))
                    picker.brightness = 1 - Math.max(0, Math.min(1, y / (height - 18)))
                    picker.sync()
                }
                onPressed: (mouse) => pickAt(mouse.x, mouse.y)
                onPositionChanged: (mouse) => { if (pressed) pickAt(mouse.x, mouse.y) }
            }
        }
        Slider {
            id: hueSlider
            width: parent.width
            implicitHeight: 30
            Accessible.name: "Tono"
            from: 0; to: 1
            value: picker.hue
            onMoved: { picker.hue = value; picker.sync() }
            background: Rectangle {
                y: (hueSlider.height - 10) / 2; width: hueSlider.width; height: 10; radius: 5
                gradient: Gradient { orientation: Gradient.Horizontal
                    GradientStop { position: 0; color: "#ff0000" }
                    GradientStop { position: .17; color: "#ffff00" }
                    GradientStop { position: .33; color: "#00ff00" }
                    GradientStop { position: .5; color: "#00ffff" }
                    GradientStop { position: .67; color: "#0000ff" }
                    GradientStop { position: .83; color: "#ff00ff" }
                    GradientStop { position: 1; color: "#ff0000" }
                }
            }
            handle: Rectangle {
                x: hueSlider.visualPosition * (hueSlider.width - width); y: (hueSlider.height - height) / 2
                width: 16; height: 22; radius: 6; color: "white"; border.width: 1; border.color: "#50000000"
            }
        }
        Row {
            width: parent.width; spacing: 8
            Rectangle { width: 34; height: 34; radius: 9; color: picker.value; border.width: 1; border.color: "#60ffffff" }
            TextField {
                id: hexField
                width: parent.width - 42; height: 34
                maximumLength: 7; selectByMouse: true
                color: "white"; font.pixelSize: 13; leftPadding: 10
                placeholderText: "#5a2a91"; placeholderTextColor: "#aebdd2"
                Accessible.name: "Código de color"
                onEditingFinished: { picker.choose(text); text = picker.value }
                background: Rectangle { radius: 8; color: "#30000000"; border.width: 1; border.color: "#40ffffff" }
            }
        }
        Flow {
            width: parent.width; spacing: 6
            Repeater {
                model: picker.swatches
                Button {
                    required property string modelData
                    width: 25; height: 25; padding: 0
                    Accessible.name: "Usar color " + modelData
                    onClicked: picker.choose(modelData)
                    background: Rectangle {
                        radius: 6; color: modelData
                        border.width: 1; border.color: parent.hovered ? "#cfe9ff" : "#40ffffff"
                    }
                }
            }
        }
        Row {
            width: parent.width; spacing: 8
            GlassButton { width: (parent.width - 8) / 2; text: "Cancelar"; onClicked: picker.close() }
            GlassButton { width: (parent.width - 8) / 2; text: "Aplicar"; onClicked: { picker.picked(picker.value); picker.close() } }
        }
    }
}
