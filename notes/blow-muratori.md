# Jonathan Blow and Casey Muratori on alternatives to OOP

Instead of starting with a class hierarchy, Blow asks which data an operation needs together. Muratori asks which operations recur in working code. These are complementary decisions: how to store data and when to introduce an abstraction. The C++ sketches below are illustrative, not transcripts.

## What exactly do they want to ditch?

In [Blow’s reply to a reader, May 29, 2014](https://www.the-witness.net/news/2014/05/witness-wednesday-on-how-to-program/), he challenges the inference that because people think in categories, software should mirror them in an object hierarchy. [Muratori’s payroll example](https://caseymuratori.com/blog_0015) makes the problem tangible. A manager can be an employee or a contractor. Where should `Manager` sit in that inheritance tree?

A possible alternative: record employment terms separately from who manages whom. Payroll can read the terms, and an org chart can read the reporting relationships. A promotion no longer requires changing what kind of worker someone is. This is my design sketch, not their payroll implementation.

In [*How to Program Independent Games*](https://www.youtube.com/watch?v=JjDsP5n2kSM), Blow makes a broader argument about time: a generalized system costs work today for cases you may never need. That criticism applies just as well to a framework built entirely out of functions.

## Jonathan Blow: organize data around the loop

In [*Data-Oriented Demo: SOA, composition*](https://www.youtube.com/watch?v=ZHqFrNyLlpA), Blow explores how to preserve expressive code while controlling memory layout. Consider moving particles. Instead of calling a virtual `update()` on each object, one function can process a **structure of arrays**:

```cpp
struct Particles {
    float x[1024], vx[1024];
    unsigned color[1024];
};

void advance(Particles& p, float dt) {
    for (int i = 0; i < 1024; ++i)
        p.x[i] += p.vx[i] * dt;
}
```

The loop reads contiguous positions and velocities without stepping over colors. The trade-off: when moving a particle to another slot, every array must move its entry together.

## Casey Muratori: extract operations from working examples

In [*Semantic Compression*](https://caseymuratori.com/blog_0015), Muratori starts with working UI code from *The Witness*. Repeated layout variables become `Panel_Layout`; repeated actions become functions such as `row()`. A small version:

```cpp
struct Layout { int y, height, gap; };

int row(Layout& l) {
    int top = l.y;
    l.y += l.height + l.gap;
    return top;
}

Layout panel{10, 24, 4};
int save_y = row(panel);    // 10
int cancel_y = row(panel);  // 38
```

The helper names what both controls need: reserve a row and advance the cursor. Neither needs to inherit from a widget class. In [*Complexity and Granularity*](https://caseymuratori.com/blog_0016), Muratori also argues for keeping lower-level operations available when a convenience helper doesn't fit.

## The surprising part: their shared example ends with an object

[In the same essay](https://caseymuratori.com/blog_0015), Muratori credits Blow with the original movement panel. You could read the sequence directly: draw a button, check whether it was pressed, act. When Muratori needed many more controls, he checked other panels and found the same layout arithmetic. He kept the sequence and extracted the arithmetic. The actual C++ result has a constructor and member functions.

The most revealing change was deleting a calculation. Originally the programmer had to specify a row count in advance to compute panel height. The layout already tracked how far it had moved. Measuring the difference between its starting and ending positions removed the need to keep a count in sync. That is compression of *knowledge*, not just fewer lines.

## Performance is a separate question

In [*“Clean” Code, Horrible Performance*](https://www.computerenhance.com/p/clean-code-horrible-performance), Muratori reports about 35 cycles per shape for a C++ virtual-call implementation and 24 for a tagged shape with a switch. These are his results for a tiny area calculation, not an estimate for a typical application. The representation changed too. The useful experiment is to compare complete designs on the workload you care about, not assign a universal cost to a method call.

## Applying the idea to MedNexus (my interpretation)

In [`retrieve()`](../ai-service/app/search.py), dense and sparse each need one encoding step. Hybrid needs both. Two conditions express all three modes, followed by one store query. Three strategy classes would have to share or duplicate those same steps. The existing `ChunkStore` still makes sense: it keeps Qdrant details out of the decision about which vectors to produce.

A useful review question: if a fourth mode arrives, does it combine the same steps, or does it require a different workflow? The answer tells you more about the next abstraction than the number of modes does.
