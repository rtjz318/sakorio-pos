package com.sakorio.pos;

import android.Manifest;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothClass;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothSocket;
import android.content.pm.PackageManager;
import android.os.Build;
import android.util.Base64;

import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.PermissionState;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;

import java.io.IOException;
import java.io.OutputStream;
import java.util.Map;
import java.util.Locale;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/**
 * Native Android Bluetooth Classic plugin for ESC/POS receipt printers.
 *
 * Android is the preferred launch route for Sakorio Bluetooth-only printing
 * because XP-80T appears as a serial-style Bluetooth printer and Android can
 * use Bluetooth Classic SPP far more directly than iPad Safari/iOS.
 *
 * The Capacitor plugin name remains Xp80tPrinter for backwards compatibility
 * with existing Sakorio APKs. The transport itself is vendor-neutral and
 * supports paired XPrinter, Epson TM and compatible ESC/POS printers that
 * expose the Bluetooth Serial Port Profile (SPP).
 *
 * Expected workflow:
 * 1. Pair the receipt printer in Android Bluetooth settings.
 * 2. Open Sakorio Android app.
 * 3. Settings > Printing scans paired devices.
 * 4. Connect to the paired ESC/POS printer.
 * 5. Sakorio sends ESC/POS receipt bytes to the printer socket.
 */
@CapacitorPlugin(
    name = "Xp80tPrinter",
    permissions = {
        @Permission(
            alias = "bluetooth",
            strings = {
                Manifest.permission.BLUETOOTH_SCAN,
                Manifest.permission.BLUETOOTH_CONNECT
            }
        )
    }
)
public class Xp80tPrinterPlugin extends Plugin {
    private static final UUID SPP_UUID =
        UUID.fromString("00001101-0000-1000-8000-00805F9B34FB");

    private BluetoothAdapter adapter;
    private final PrinterIo io = new PrinterIo();
    private final Map<String, BluetoothSocket> sockets = new ConcurrentHashMap<>();
    private final Map<String, BluetoothDevice> connectedDevices = new ConcurrentHashMap<>();

    @Override
    public void load() {
        adapter = BluetoothAdapter.getDefaultAdapter();
    }

    @PluginMethod
    public void requestPermissions(PluginCall call) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S
            && getPermissionState("bluetooth") != PermissionState.GRANTED) {
            requestAllPermissions(call, "bluetoothPermissionsCallback");
            return;
        }
        resolvePermissionStatus(call);
    }

    @PermissionCallback
    private void bluetoothPermissionsCallback(PluginCall call) {
        resolvePermissionStatus(call);
    }

    private void resolvePermissionStatus(PluginCall call) {
        JSObject result = new JSObject();
        result.put("bluetooth", hasBluetoothConnectPermission() ? "granted" : "prompt");
        call.resolve(result);
    }

    @PluginMethod
    public void scan(PluginCall call) {
        if (adapter == null) {
            call.reject("Bluetooth is not supported on this Android device");
            return;
        }
        if (!adapter.isEnabled()) {
            call.reject("Bluetooth is turned off");
            return;
        }
        if (!hasBluetoothConnectPermission()) {
            call.reject("Bluetooth permission is required");
            return;
        }

        JSArray devices = new JSArray();
        Set<BluetoothDevice> bondedDevices = adapter.getBondedDevices();
        for (BluetoothDevice device : bondedDevices) {
            String name = safeName(device);
            if (isLikelyReceiptPrinter(device, name)) {
                JSObject item = new JSObject();
                item.put("id", device.getAddress());
                item.put("name", name);
                item.put("vendor", detectVendor(name));
                item.put("protocol", "escpos");
                item.put("transport", "androidBluetoothSpp");
                devices.put(item);
            }
        }

        JSObject result = new JSObject();
        result.put("devices", devices);
        call.resolve(result);
    }

    @PluginMethod
    public void connect(PluginCall call) {
        String deviceId = call.getString("deviceId");
        if (deviceId == null || deviceId.trim().isEmpty()) {
            call.reject("deviceId is required");
            return;
        }
        if (adapter == null) {
            call.reject("Bluetooth is not supported on this Android device");
            return;
        }
        if (!hasBluetoothConnectPermission()) {
            call.reject("Bluetooth permission is required");
            return;
        }

        io.submit(normalizeDeviceId(deviceId), () -> connectDevice(call, deviceId));
    }

    private void connectDevice(PluginCall call, String deviceId) {
        try {
            BluetoothDevice device = adapter.getRemoteDevice(deviceId);
            String key = normalizeDeviceId(device.getAddress());
            disconnectSocket(key);
            adapter.cancelDiscovery();
            BluetoothSocket nextSocket = connectSpp(device);
            synchronized (io) {
                if (io.closed) {
                    nextSocket.close();
                    call.reject("Printer service closed");
                    return;
                }
                sockets.put(key, nextSocket);
                connectedDevices.put(key, device);
            }

            JSObject result = new JSObject();
            result.put("connected", true);
            result.put("deviceId", key);
            result.put("deviceName", safeName(device));
            result.put("vendor", detectVendor(safeName(device)));
            result.put("protocol", "escpos");
            result.put("transport", "androidBluetoothSpp");
            call.resolve(result);
        } catch (Exception error) {
            disconnectSocket(normalizeDeviceId(deviceId));
            call.reject("Could not connect to Bluetooth ESC/POS printer: " + error.getMessage(), error);
        }
    }

    @PluginMethod
    public void disconnect(PluginCall call) {
        String deviceId = call.getString("deviceId");
        if (deviceId == null || deviceId.trim().isEmpty()) {
            io.disconnectAll(this::disconnectSocket, call::resolve);
        } else {
            String key = normalizeDeviceId(deviceId);
            io.submit(key, () -> {
                disconnectSocket(key);
                call.resolve();
            });
        }
    }

    @PluginMethod
    public void print(PluginCall call) {
        String base64 = call.getString("payloadBase64");
        if (base64 == null || base64.trim().isEmpty()) {
            call.reject("payloadBase64 is required");
            return;
        }
        String deviceId = resolvePrintDeviceId(call.getString("deviceId"));
        if (deviceId == null) {
            call.reject("deviceId is required when more than one Bluetooth printer is configured");
            return;
        }
        io.submit(deviceId, () -> printDevice(call, deviceId, base64));
    }

    private void printDevice(PluginCall call, String deviceId, String base64) {
        BluetoothSocket socket = sockets.get(deviceId);
        if (socket == null || !socket.isConnected()) {
            call.reject("Bluetooth ESC/POS printer is not connected: " + deviceId);
            return;
        }

        try {
            byte[] payload = Base64.decode(base64, Base64.DEFAULT);
            PrinterIo.write(socket.getOutputStream(), payload);

            JSObject result = new JSObject();
            result.put("printed", true);
            result.put("deviceId", deviceId);
            call.resolve(result);
        } catch (Exception error) {
            disconnectSocket(deviceId);
            call.reject("ESC/POS print failed: " + error.getMessage(), error);
        }
    }

    @PluginMethod
    public void getStatus(PluginCall call) {
        String requestedId = call.getString("deviceId");
        String deviceId = requestedId == null || requestedId.trim().isEmpty()
            ? null
            : normalizeDeviceId(requestedId);
        BluetoothSocket socket = deviceId == null ? null : sockets.get(deviceId);
        BluetoothDevice connectedDevice = deviceId == null ? null : connectedDevices.get(deviceId);
        JSObject result = new JSObject();
        boolean connected = deviceId == null
            ? sockets.values().stream().anyMatch(BluetoothSocket::isConnected)
            : socket != null && socket.isConnected();
        result.put("connected", connected);
        result.put("connectedCount", connectedPrinterCount());
        if (deviceId != null) {
            result.put("deviceId", deviceId);
        }
        if (connectedDevice != null) {
            String name = safeName(connectedDevice);
            result.put("deviceName", name);
            result.put("vendor", detectVendor(name));
        }
        result.put("protocol", "escpos");
        result.put("transport", connected ? "androidBluetoothSpp" : "notConnected");
        call.resolve(result);
    }

    private int connectedPrinterCount() {
        int count = 0;
        for (BluetoothSocket candidate : sockets.values()) {
            if (candidate != null && candidate.isConnected()) {
                count += 1;
            }
        }
        return count;
    }

    private String resolvePrintDeviceId(String requestedId) {
        if (requestedId != null && !requestedId.trim().isEmpty()) {
            return normalizeDeviceId(requestedId);
        }
        String only = null;
        for (Map.Entry<String, BluetoothSocket> entry : sockets.entrySet()) {
            if (entry.getValue() == null || !entry.getValue().isConnected()) {
                continue;
            }
            if (only != null) {
                return null;
            }
            only = entry.getKey();
        }
        return only;
    }

    private BluetoothSocket connectSpp(BluetoothDevice device) throws Exception {
        BluetoothSocket secureSocket = device.createRfcommSocketToServiceRecord(SPP_UUID);
        try {
            secureSocket.connect();
            return secureSocket;
        } catch (Exception secureError) {
            try {
                secureSocket.close();
            } catch (Exception ignored) {
                // Continue with the insecure SPP fallback.
            }

            // Some paired Epson TM and generic ESC/POS adapters expose SPP but
            // reject the authenticated RFCOMM path. Android's insecure socket
            // is still restricted to a device already paired by the operator.
            BluetoothSocket fallbackSocket =
                device.createInsecureRfcommSocketToServiceRecord(SPP_UUID);
            try {
                fallbackSocket.connect();
                return fallbackSocket;
            } catch (Exception fallbackError) {
                try {
                    fallbackSocket.close();
                } catch (Exception ignored) {
                    // Preserve the useful connection error below.
                }
                throw fallbackError;
            }
        }
    }

    private boolean isLikelyReceiptPrinter(BluetoothDevice device, String name) {
        String lower = name.toLowerCase(Locale.ROOT);
        boolean printerName =
            lower.contains("printer")
                || lower.contains("xprinter")
                || lower.startsWith("xp")
                || lower.contains("epson")
                || lower.startsWith("tm-")
                || lower.startsWith("tm_")
                || lower.startsWith("tm ")
                || lower.contains("receipt")
                || lower.contains("pos-")
                || lower.contains("80")
                || lower.contains("58");
        BluetoothClass bluetoothClass = device.getBluetoothClass();
        boolean imagingDevice = bluetoothClass != null
            && bluetoothClass.getMajorDeviceClass() == BluetoothClass.Device.Major.IMAGING;
        return printerName || imagingDevice;
    }

    private String detectVendor(String name) {
        String lower = name.toLowerCase(Locale.ROOT);
        if (lower.contains("epson")
            || lower.startsWith("tm-")
            || lower.startsWith("tm_")
            || lower.startsWith("tm ")) {
            return "epson";
        }
        if (lower.contains("xprinter") || lower.startsWith("xp")) {
            return "xprinter";
        }
        return "generic";
    }

    private boolean hasBluetoothConnectPermission() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) {
            return true;
        }
        return getContext().checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT)
            == PackageManager.PERMISSION_GRANTED;
    }

    private String safeName(BluetoothDevice device) {
        if (!hasBluetoothConnectPermission()) {
            return "Bluetooth printer";
        }
        String name = device.getName();
        return name == null || name.trim().isEmpty() ? "Bluetooth printer" : name;
    }

    private String normalizeDeviceId(String deviceId) {
        return deviceId == null ? "" : deviceId.trim().toUpperCase(Locale.ROOT);
    }

    private void disconnectSocket(String deviceId) {
        BluetoothSocket socket = sockets.remove(deviceId);
        connectedDevices.remove(deviceId);
        try {
            if (socket != null) {
                socket.close();
            }
        } catch (Exception ignored) {
            // Closing an already-dropped Bluetooth socket is safe to ignore.
        }
    }

    @Override
    protected void handleOnDestroy() {
        io.close();
        for (String deviceId : sockets.keySet()) {
            disconnectSocket(deviceId);
        }
        super.handleOnDestroy();
    }
}

// Capacitor dispatches all plugins on one thread. Never make a working till
// wait for another Bluetooth device's connect timeout. Keep each device FIFO.
final class PrinterIo {
    private final Map<String, ThreadPoolExecutor> queues = new ConcurrentHashMap<>();
    boolean closed;

    synchronized void submit(String id, Runnable work) {
        if (closed) return;
        queues.computeIfAbsent(id, key -> new ThreadPoolExecutor(
            0, 1, 30L, TimeUnit.SECONDS, new LinkedBlockingQueue<>()
        )).execute(work);
    }

    synchronized void disconnectAll(java.util.function.Consumer<String> disconnect, Runnable done) {
        if (queues.isEmpty()) {
            done.run();
            return;
        }
        java.util.concurrent.atomic.AtomicInteger remaining =
            new java.util.concurrent.atomic.AtomicInteger(queues.size());
        queues.forEach((id, queue) -> queue.execute(() -> {
            disconnect.accept(id);
            if (remaining.decrementAndGet() == 0) done.run();
        }));
    }

    synchronized void close() {
        closed = true;
        queues.values().forEach(ThreadPoolExecutor::shutdownNow);
        queues.clear();
    }

    static void write(OutputStream output, byte[] payload) throws IOException {
        // Bounded writes permit socket backpressure. Flush at the receipt boundary,
        // not after every fragment of a raster image.
        for (int offset = 0; offset < payload.length; offset += 1024) {
            output.write(payload, offset, Math.min(1024, payload.length - offset));
        }
        output.flush();
    }
}
