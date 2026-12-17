using System;
using System.Collections.Generic;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Automation;

public static class DesktopInspect {
    public static int Main(string[] args) {
        try {
            long hwnd;
            if (args.Length != 1 || !long.TryParse(args[0], out hwnd) || hwnd <= 0) return 2;
            Console.OutputEncoding = new UTF8Encoding(false);
            var root = AutomationElement.FromHandle(new IntPtr(hwnd));
            var pending = new Queue<Tuple<AutomationElement,int>>();
            var nodes = new List<object>();
            pending.Enqueue(Tuple.Create(root,0));
            var walker = TreeWalker.ControlViewWalker;
            while (pending.Count > 0 && nodes.Count < 128) {
                var pair = pending.Dequeue();
                var current = pair.Item1.Current;
                var rectangle = current.BoundingRectangle;
                // Names, values and text patterns are intentionally never queried.
                nodes.Add(new { depth=pair.Item2, type=current.ControlType.Id,
                    enabled=current.IsEnabled, offscreen=current.IsOffscreen, password=current.IsPassword,
                    rect=new double[]{rectangle.Left,rectangle.Top,rectangle.Right,rectangle.Bottom} });
                if (pair.Item2 >= 6 || current.IsPassword) continue;
                var child = walker.GetFirstChild(pair.Item1);
                while (child != null && pending.Count < 128) {
                    pending.Enqueue(Tuple.Create(child,pair.Item2+1));
                    child = walker.GetNextSibling(child);
                }
            }
            Console.WriteLine(new JavaScriptSerializer().Serialize(new {controls=nodes,truncated=pending.Count>0}));
            return 0;
        } catch (Exception error) { Console.Error.WriteLine(error.GetType().Name); return 2; }
    }
}
