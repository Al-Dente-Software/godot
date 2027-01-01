using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using Godot;

namespace GodotTools.Export
{
    /// <summary>
    /// Finds the GDExtensions of a web export. They're side modules like Godot itself, and .NET's main module has
    /// to be linked against them: that's how it knows which functions of the C and C++ libraries to keep for them.
    /// </summary>
    internal static class WebExtensions
    {
        private const string ExtensionListPath = "res://.godot/extension_list.cfg";

        /// <summary>
        /// Copies the extensions' libraries to <paramref name="outputDir"/>, where Browser.targets looks for them.
        /// The game loads the ones that the export puts next to its page.
        /// </summary>
        public static void Prepare(string[] features, string outputDir)
        {
            if (!Godot.FileAccess.FileExists(ExtensionListPath))
                return;

            var featureSet = features.ToHashSet();

            foreach (string line in Godot.FileAccess.GetFileAsString(ExtensionListPath).Split('\n'))
            {
                string extensionPath = line.Trim();
                if (extensionPath.Length == 0)
                    continue;

                using var config = new ConfigFile();
                if (config.Load(extensionPath) != Error.Ok)
                    throw new InvalidOperationException($"Failed to load GDExtension file: '{extensionPath}'.");

                string? library = FindLibrary(config, featureSet);
                if (string.IsNullOrEmpty(library))
                    continue;

                if (library.IsRelativePath())
                    library = extensionPath.GetBaseDir().PathJoin(library);

                System.IO.Directory.CreateDirectory(outputDir);
                // The main module looks for it by this name, so it has to stay the same.
                System.IO.File.Copy(ProjectSettings.GlobalizePath(library), Path.Combine(outputDir, library.GetFile()), overwrite: true);
            }
        }

        // Same rules as GDExtensionLibraryLoader::find_extension_library: the most specific match wins.
        private static string? FindLibrary(ConfigFile config, HashSet<string> features)
        {
            if (!config.HasSection("libraries"))
                return null;

            string? bestKey = config.GetSectionKeys("libraries")
                .Where(key => key.Split('.').All(tag => features.Contains(tag.Trim())))
                .MaxBy(key => key.Split('.').Length);

            return bestKey is null ? null : config.GetValue("libraries", bestKey).AsString();
        }
    }
}
