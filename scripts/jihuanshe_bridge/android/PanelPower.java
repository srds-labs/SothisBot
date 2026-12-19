import android.os.IBinder;
import java.lang.reflect.Method;

/** 已授权专用设备的主物理面板开关；不创建虚拟屏幕。 */
public final class PanelPower {
    public static void main(String[] args) throws Exception {
        if (args.length != 1 || !(args[0].equals("0") || args[0].equals("2"))) {
            throw new IllegalArgumentException("Expected panel mode 0 or 2");
        }
        Class<?> factory = Class.forName("com.android.internal.os.ClassLoaderFactory");
        Method create = factory.getDeclaredMethod("createClassLoader", String.class,
                String.class, String.class, ClassLoader.class, int.class, boolean.class, String.class);
        ClassLoader loader = (ClassLoader) create.invoke(null, System.getenv("SYSTEMSERVERCLASSPATH"),
                null, null, ClassLoader.getSystemClassLoader(), 0, true, null);
        Class<?> control = loader.loadClass("com.android.server.display.DisplayControl");
        Method nativeLoad = Runtime.class.getDeclaredMethod("loadLibrary0", Class.class, String.class);
        nativeLoad.setAccessible(true);
        nativeLoad.invoke(Runtime.getRuntime(), control, "android_servers");
        long[] ids = (long[]) control.getMethod("getPhysicalDisplayIds").invoke(null);
        if (ids.length != 1) throw new IllegalStateException("Expected one physical display");
        Object token = control.getMethod("getPhysicalDisplayToken", long.class).invoke(null, ids[0]);
        Class.forName("android.view.SurfaceControl")
                .getMethod("setDisplayPowerMode", IBinder.class, int.class)
                .invoke(null, token, Integer.parseInt(args[0]));
    }
}
