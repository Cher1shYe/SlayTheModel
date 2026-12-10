using MegaCrit.Sts2.Core.Settings;

namespace SlayTheModel.Headless;

/// <summary>宿主实验开关；默认值保持现有原生对照行为。</summary>
internal static class NativeHostConfig
{
    public static FastModeType ReadFastMode()
    {
        string? value = System.Environment.GetEnvironmentVariable("STS2_HEADLESS_FAST_MODE");
        if (string.IsNullOrWhiteSpace(value)) return FastModeType.Fast;
        return value.Trim().ToLowerInvariant() switch
        {
            "fast" => FastModeType.Fast,
            "instant" => FastModeType.Instant,
            _ => throw new ArgumentException("STS2_HEADLESS_FAST_MODE 只支持 fast 或 instant。")
        };
    }
}
