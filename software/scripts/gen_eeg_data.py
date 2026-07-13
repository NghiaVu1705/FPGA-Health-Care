import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

# =========================
# Config
# =========================
fs = 256                 # Sampling rate Hz
duration = 10            # seconds
n_channels = 19          # EEG channels
random_seed = 42

np.random.seed(random_seed)

channels = [
    "Fp1", "Fp2", "F3", "F4", "C3", "C4", "P3", "P4",
    "O1", "O2", "F7", "F8", "T3", "T4", "T5", "T6",
    "Fz", "Cz", "Pz"
]

t = np.arange(0, duration, 1 / fs)


# =========================
# EEG rhythm generator
# =========================
def sine_wave(freq, amp, phase, t):
    return amp * np.sin(2 * np.pi * freq * t + phase)


def generate_normal_eeg_channel(t):
    """
    Generate one synthetic normal EEG channel.
    Unit: microvolt (µV)
    """
    # Normal EEG rhythms
    delta = sine_wave(
        freq=np.random.uniform(1, 4),
        amp=np.random.uniform(5, 15),
        phase=np.random.uniform(0, 2 * np.pi),
        t=t
    )

    theta = sine_wave(
        freq=np.random.uniform(4, 8),
        amp=np.random.uniform(5, 12),
        phase=np.random.uniform(0, 2 * np.pi),
        t=t
    )

    alpha = sine_wave(
        freq=np.random.uniform(8, 13),
        amp=np.random.uniform(20, 50),
        phase=np.random.uniform(0, 2 * np.pi),
        t=t
    )

    beta = sine_wave(
        freq=np.random.uniform(13, 30),
        amp=np.random.uniform(3, 10),
        phase=np.random.uniform(0, 2 * np.pi),
        t=t
    )

    # Gaussian noise
    noise = np.random.normal(0, 5, len(t))

    # Slow amplitude modulation
    modulation = 1 + 0.1 * np.sin(2 * np.pi * 0.2 * t)

    eeg = modulation * (delta + theta + alpha + beta) + noise

    return eeg


def generate_epileptic_eeg_channel(t):
    """
    Generate one synthetic epileptic EEG channel showing seizure activity.
    Seizure occurs between 3.0s and 8.0s (3Hz spike-and-wave discharges).
    """
    # Seizure occurs between t = 3.0s and t = 8.0s
    seizure_mask = (t >= 3.0) & (t <= 8.0)

    # 1. Normal background (pre/post-ictal)
    bg = generate_normal_eeg_channel(t)

    # 2. Seizure pattern: high amplitude 3 Hz spike-and-wave discharges
    # Slow wave component (3 Hz)
    slow_wave = np.random.uniform(60, 90) * np.sin(2 * np.pi * 3.0 * t + np.random.uniform(0, 2*np.pi))
    # Sharp negative spike component repeated every 1/3 second (3 Hz)
    spike_period = 1.0 / 3.0
    phase_wrapped = (t % spike_period) - (spike_period / 2)
    spike = -np.random.uniform(150, 200) * np.exp(-((phase_wrapped) / 0.015)**2)

    seizure_signal = slow_wave + spike

    # High-frequency muscle artifact/noise often seen in seizures
    muscle_noise = np.random.normal(0, 15, len(t))
    seizure_signal += muscle_noise

    # Combine signals
    eeg = np.copy(bg)
    eeg[seizure_mask] = seizure_signal[seizure_mask]

    # 3. Post-ictal depression/slowing (8.0s to 10.0s)
    post_ictal_mask = (t > 8.0) & (t <= 10.0)
    post_ictal = 0.3 * bg + 10 * np.sin(2 * np.pi * 1.5 * t)
    eeg[post_ictal_mask] = post_ictal[post_ictal_mask]

    return eeg


def generate_alzheimer_eeg_channel(t):
    """
    Generate one synthetic Alzheimer's EEG channel.
    Characterized by EEG slowing: increased delta/theta, decreased alpha/beta.
    """
    # Increased delta activity
    delta = sine_wave(
        freq=np.random.uniform(1.0, 3.5),
        amp=np.random.uniform(15, 30),
        phase=np.random.uniform(0, 2 * np.pi),
        t=t
    )

    # Increased theta activity
    theta = sine_wave(
        freq=np.random.uniform(4.0, 7.5),
        amp=np.random.uniform(15, 25),
        phase=np.random.uniform(0, 2 * np.pi),
        t=t
    )

    # Slowed and reduced alpha activity
    alpha = sine_wave(
        freq=np.random.uniform(7.5, 9.0),  # shifted down from 8-13 Hz
        amp=np.random.uniform(5, 15),     # reduced amplitude
        phase=np.random.uniform(0, 2 * np.pi),
        t=t
    )

    # Reduced beta activity
    beta = sine_wave(
        freq=np.random.uniform(12, 16),   # shifted down from 13-30 Hz
        amp=np.random.uniform(1, 5),      # reduced amplitude
        phase=np.random.uniform(0, 2 * np.pi),
        t=t
    )

    # Noise
    noise = np.random.normal(0, 4, len(t))

    # Less amplitude modulation
    modulation = 1 + 0.05 * np.sin(2 * np.pi * 0.1 * t)

    eeg = modulation * (delta + theta + alpha + beta) + noise

    return eeg


# =========================
# Generate & Save Data
# =========================
conditions = {
    "normal": generate_normal_eeg_channel,
    "epilepsy": generate_epileptic_eeg_channel,
    "alzheimer": generate_alzheimer_eeg_channel
}

dfs = {}

for cond_name, gen_func in conditions.items():
    eeg_data = np.zeros((len(t), n_channels))
    for ch in range(n_channels):
        eeg_data[:, ch] = gen_func(t)

    df = pd.DataFrame(eeg_data, columns=channels)
    df.insert(0, "time_sec", t)

    # Save CSV
    output_file = f"synthetic_{cond_name}_eeg.csv"
    df.to_csv(output_file, index=False)
    print(f"Saved {cond_name} EEG data to: {output_file}")
    dfs[cond_name] = df


# =========================
# Plot sample channels
# =========================
fig, axes = plt.subplots(3, 1, figsize=(15, 12), sharex=True)
offset = 120
plot_channels = ["Fp1", "Cz", "O1", "Pz", "F4"]
colors = ['#1f77b4', '#ff7f0e', '#2ca02c', '#d62728', '#9467bd']

for idx, (cond_name, df) in enumerate(dfs.items()):
    ax = axes[idx]
    for_i = 0
    for ch in plot_channels:
        ax.plot(t, df[ch] + for_i * offset, label=ch, color=colors[for_i], alpha=0.85, linewidth=1.2)
        for_i += 1

    ax.set_ylabel("Amplitude + offset (µV)", fontsize=10)
    ax.set_title(f"Synthetic {cond_name.capitalize()} EEG Data", fontsize=12, fontweight='bold')
    ax.grid(True, linestyle='--', alpha=0.5)

    if idx == 0:
        ax.legend(loc="upper right", ncol=len(plot_channels))

    # Highlight seizure interval in epilepsy
    if cond_name == "epilepsy":
        ax.axvspan(3.0, 8.0, color='red', alpha=0.1, label='Seizure Zone')
        # Annotate seizure
        ax.text(5.5, offset * len(plot_channels) - 20, 'Seizure (Ictal) Period',
                color='darkred', weight='bold', ha='center', bbox=dict(facecolor='white', alpha=0.8))

axes[-1].set_xlabel("Time (seconds)", fontsize=11)
plt.tight_layout()
plt.savefig("eeg_comparison_plot.png", dpi=300)
print("Saved comparison plot to: eeg_comparison_plot.png")
plt.show()
